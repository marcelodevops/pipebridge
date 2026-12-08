"""Slice 3 tests: evaluator helper, one-time stage evaluation, step gating, and integration."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from pipebridge.cli import main
from pipebridge.credentialdiscovery import DiscoveryInventoryResult
from pipebridge.credentialreport import build_credential_discovery_artifacts
from pipebridge.findings import (
    PB_CRED_SETUP,
    PB_STASH_CONDITIONAL,
    PB_TOOLS,
    PB_WHEN,
)


def _run_evaluator(
    script_path: Path,
    ast_json: str,
    env: dict[str, str],
    github_output: Path | None,
) -> subprocess.CompletedProcess[str]:
    clean_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    clean_env.update(env)
    if github_output is not None:
        clean_env["GITHUB_OUTPUT"] = str(github_output)
    return subprocess.run(
        [sys.executable, str(script_path), ast_json],
        env=clean_env,
        capture_output=True,
        text=True,
    )


def _extract_step_id_and_ast_cmd(step: dict) -> tuple[str, str]:
    return step["id"], step["run"]


def _run_generated_steps_locally(
    steps: list[dict],
    *,
    work_dir: Path,
    job_env: dict[str, str],
    scripts_dir: Path,
) -> dict[str, dict]:
    """Execute generated shell steps locally under bash with GITHUB_OUTPUT & GITHUB_ENV."""
    work_dir.mkdir(parents=True, exist_ok=True)
    gh_env_file = work_dir / "github_env.txt"
    gh_env_file.write_text("", encoding="utf-8")
    outputs_by_id: dict[str, dict[str, str]] = {}
    step_outcomes: dict[str, dict] = {}
    job_failed = False

    # Copy scripts into work_dir/<scripts_dir> (e.g. work_dir/out/scripts)
    target_scripts = work_dir / scripts_dir
    if scripts_dir.resolve() != target_scripts.resolve():
        shutil.copytree(scripts_dir, target_scripts, dirs_exist_ok=True)

    runtime_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "RUNNER_TEMP": str(work_dir / "runner_temp"),
        "GITHUB_WORKSPACE": str(work_dir),
        "GITHUB_ENV": str(gh_env_file),
    }
    (work_dir / "runner_temp").mkdir(exist_ok=True)
    runtime_env.update(job_env)

    for step in steps:
        name = step["name"]
        cond = step.get("if")
        if cond == "always()":
            should_run = True
        elif cond is None:
            should_run = not job_failed
        elif cond.startswith("steps.") and cond.endswith(".outputs.run == 'true'"):
            ref_id = cond[len("steps.") : -len(".outputs.run == 'true'")]
            should_run = (not job_failed) and (
                outputs_by_id.get(ref_id, {}).get("run") == "true"
            )
        else:
            raise AssertionError(f"Unexpected if condition in test harness: {cond!r}")

        if not should_run:
            step_outcomes[name] = {"status": "skipped"}
            continue
        if "uses" in step:
            step_outcomes[name] = {"status": "passed_uses"}
            continue

        # Load prior GITHUB_ENV updates
        for line in gh_env_file.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                runtime_env[k] = v

        step_out_file = work_dir / f"gh_out_{len(step_outcomes)}.txt"
        step_out_file.write_text("", encoding="utf-8")

        step_env = dict(runtime_env)
        step_env["GITHUB_OUTPUT"] = str(step_out_file)
        for k, v in (step.get("env") or {}).items():
            step_env[k] = str(v)

        proc = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
            cwd=work_dir,
            env=step_env,
            capture_output=True,
            text=True,
        )
        parsed_out: dict[str, str] = {}
        for line in step_out_file.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                parsed_out[k] = v
        if "id" in step:
            outputs_by_id[step["id"]] = parsed_out
        if proc.returncode != 0 and not step.get("continue-on-error"):
            job_failed = True
        step_outcomes[name] = {
            "status": "passed" if proc.returncode == 0 else "failed",
            "returncode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "outputs": parsed_out,
        }

    return step_outcomes


# ---------------------------------------------------------------------------
# 1. Real generated evaluator execution across edge cases & security bounds
# ---------------------------------------------------------------------------


def test_real_generated_evaluator_semantics_and_bounds(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        """pipeline {
    agent any
    stages {
        stage('Edge') {
            when {
                allOf {
                    environment name: 'EMPTY_OK', value: ''
                    environment name: 'UNSET_OK', value: ''
                    environment name: 'LITERAL_NULL', value: 'null'
                    environment name: 'LITERAL_FALSE', value: 'false'
                    environment name: 'LITERAL_ZERO', value: '0'
                    anyOf {
                        environment name: 'lower_case_var', value: 'ExactCase'
                        not { environment name: 'BLOCK', value: 'yes' }
                    }
                }
            }
            steps { sh 'echo edge' }
        }
    }
}
""",
        encoding="utf-8",
    )
    out = Path("out")
    assert main(["convert", str(jf), "--output", str(out)]) == 0
    eval_script = out / "scripts" / "pipebridge_when.py"
    assert eval_script.exists()

    wf = yaml.safe_load((out / "workflow.yml").read_text(encoding="utf-8"))
    eval_step = wf["jobs"]["migrated-pipeline"]["steps"][1]
    assert eval_step["name"] == "Evaluate when (Edge)"
    assert eval_step["id"] == "pb_when_edge"

    # Extract exact AST JSON by running the generated shell command's python argv
    # or inspecting serialized AST via wheneval
    from pipebridge.analysis import analyze_source
    from pipebridge.wheneval import dumps_when_ast

    res = analyze_source(jf.read_text(encoding="utf-8"), source_path=str(jf))
    ast_json = dumps_when_ast(res.pipeline.stages[0].when)

    # 1) All conditions satisfied: EMPTY_OK="" (explicit empty), UNSET_OK unset,
    #    case-insensitive name LOWER_CASE_VAR="ExactCase", BLOCK="no"
    gh_out = tmp_path / "out_true.txt"
    p_true = _run_evaluator(
        eval_script,
        ast_json,
        {
            "EMPTY_OK": "",
            "LITERAL_NULL": "null",
            "LITERAL_FALSE": "false",
            "LITERAL_ZERO": "0",
            "LOWER_CASE_VAR": "ExactCase",
            "BLOCK": "yes",
        },
        gh_out,
    )
    assert p_true.returncode == 0
    assert gh_out.read_text(encoding="utf-8") == "run=true\n"

    # 2) Unset does NOT match value: 'null'; case-sensitive value fails; not{BLOCK='yes'} fails
    gh_out2 = tmp_path / "out_false.txt"
    p_false = _run_evaluator(
        eval_script,
        ast_json,
        {
            "EMPTY_OK": "",
            "LITERAL_FALSE": "false",
            "LITERAL_ZERO": "0",
            "LOWER_CASE_VAR": "exactcase",
            "BLOCK": "yes",
        },
        gh_out2,
    )
    assert p_false.returncode == 0
    assert gh_out2.read_text(encoding="utf-8") == "run=false\n"

    # 3) Same-valued case-variant aliases agree
    alias_ast = json.dumps({"op": "env", "name": "DEPLOY", "value": "prod"})
    gh_out_alias = tmp_path / "out_alias.txt"
    p_alias = _run_evaluator(
        eval_script,
        alias_ast,
        {"DEPLOY": "prod", "deploy": "prod"},
        gh_out_alias,
    )
    assert p_alias.returncode == 0
    assert gh_out_alias.read_text(encoding="utf-8") == "run=true\n"

    # 4) Conflicting case-variant aliases fail closed WITHOUT exposing values or writing output
    gh_out_conflict = tmp_path / "out_conflict.txt"
    p_conflict = _run_evaluator(
        eval_script,
        alias_ast,
        {"DEPLOY": "SECRET_VAL_A", "deploy": "SECRET_VAL_B"},
        gh_out_conflict,
    )
    assert p_conflict.returncode != 0
    assert not gh_out_conflict.exists()
    assert "DEPLOY" in p_conflict.stderr and "deploy" in p_conflict.stderr
    assert "SECRET_VAL_A" not in p_conflict.stderr and "SECRET_VAL_B" not in p_conflict.stderr
    assert "SECRET_VAL_A" not in p_conflict.stdout and "SECRET_VAL_B" not in p_conflict.stdout

    # 5) Invalid / over-depth / missing GITHUB_OUTPUT fail cleanly
    for bad_ast in [
        "not-json",
        "{}",
        json.dumps({"op": "exec", "cmd": "id"}),
        json.dumps({"op": "env", "name": "", "value": "x"}),
        json.dumps({"op": "env", "name": "A", "value": "x", "extra": 1}),
        json.dumps({"op": "allOf", "conditions": []}),
    ]:
        gh_bad = tmp_path / "out_bad.txt"
        p_bad = _run_evaluator(eval_script, bad_ast, {}, gh_bad)
        assert p_bad.returncode != 0
        assert not gh_bad.exists()

    # Depth 21 rejected by evaluator
    deep = {"op": "env", "name": "A", "value": "1"}
    for _ in range(20):
        deep = {"op": "not", "condition": deep}
    gh_deep = tmp_path / "out_deep.txt"
    assert _run_evaluator(eval_script, json.dumps(deep), {"A": "1"}, gh_deep).returncode != 0
    assert not gh_deep.exists()

    # Missing GITHUB_OUTPUT fails
    p_no_out = _run_evaluator(eval_script, alias_ast, {"DEPLOY": "prod"}, None)
    assert p_no_out.returncode != 0


def test_unicode_quoting_and_injection_payloads_end_to_end(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    jf = tmp_path / "Jenkinsfile"
    # Single-quoted Groovy literal with ${{ secrets.TOKEN }}, $(touch pwn), backticks,
    # backslashes, quotes, and Unicode
    jf.write_text(
        """pipeline {
    agent any
    stages {
        stage('Special') {
            when {
                allOf {
                    environment name: 'SPECIAL', value: 'café \\\\ "q" $(touch pwn) `id` ${{ secrets.TOKEN }}'
                    environment name: 'SQ', value: 'it\\'s ok'
                }
            }
            steps {
                sh 'echo "SPECIAL_MATCHED"'
            }
        }
    }
}
""",
        encoding="utf-8",
    )
    out = Path("out")
    assert main(["convert", str(jf), "--output", str(out)]) == 0
    wf_text = (out / "workflow.yml").read_text(encoding="utf-8")
    # No unescaped ${{ secrets.TOKEN }} in workflow.yml
    assert "${{ secrets.TOKEN }}" not in wf_text

    wf = yaml.safe_load(wf_text)
    steps = wf["jobs"]["migrated-pipeline"]["steps"]
    outcomes = _run_generated_steps_locally(
        steps,
        work_dir=tmp_path / "run_special",
        job_env={
            "SPECIAL": 'café \\ "q" $(touch pwn) `id` ${{ secrets.TOKEN }}',
            "SQ": "it's ok",
        },
        scripts_dir=out / "scripts",
    )
    assert outcomes["Evaluate when (Special)"]["outputs"]["run"] == "true"
    assert outcomes["Special"]["status"] == "passed"
    assert "SPECIAL_MATCHED" in outcomes["Special"]["stdout"]
    assert not (tmp_path / "run_special" / "pwn").exists()


# ---------------------------------------------------------------------------
# 2. Sequential execution, one-time evaluation, failure isolation, precedence
# ---------------------------------------------------------------------------


def test_sequential_stage_isolation_one_time_eval_and_env_precedence(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        """pipeline {
    agent any
    environment {
        FLAG = 'initial'
    }
    stages {
        stage('Prepare') {
            steps {
                sh 'echo "TARGET=from_github_env" >> "$GITHUB_ENV"'
                sh 'echo "STAGE1_OK"'
            }
        }
        stage('Skipped') {
            when { environment name: 'FLAG', value: 'run_me' }
            steps {
                sh 'echo "SKIPPED_SHOULD_NOT_RUN"'
            }
        }
        stage('OneTimeAndOverride') {
            when { environment name: 'TARGET', value: 'from_github_env' }
            environment {
                TARGET = 'step_override'
            }
            steps {
                sh 'echo "TARGET=mutated_mid_stage" >> "$GITHUB_ENV"'
                sh 'test "$TARGET" = step_override && echo "STEP2_AFTER_MUTATION"'
            }
        }
    }
}
""",
        encoding="utf-8",
    )
    out = Path("out")
    assert main(["convert", str(jf), "--output", str(out)]) == 0
    wf = yaml.safe_load((out / "workflow.yml").read_text(encoding="utf-8"))
    job = wf["jobs"]["migrated-pipeline"]
    steps = job["steps"]

    # Implicit checkout is ungated
    assert steps[0]["name"] == "Checkout source (implicit)"
    assert "if" not in steps[0]

    # Run locally: Stage 2 skipped, Stage 3 runs both steps despite mid-stage mutation
    work = tmp_path / "run_ok"
    work.mkdir()
    outcomes = _run_generated_steps_locally(
        steps,
        work_dir=work,
        job_env=job["env"],
        scripts_dir=out / "scripts",
    )
    assert outcomes["Prepare"]["status"] == "passed"
    assert outcomes["Evaluate when (Skipped)"]["outputs"]["run"] == "false"
    assert outcomes["Skipped"]["status"] == "skipped"
    assert outcomes["Evaluate when (OneTimeAndOverride)"]["outputs"]["run"] == "true"
    assert outcomes["OneTimeAndOverride"]["status"] == "passed"
    assert outcomes["OneTimeAndOverride (step 2)"]["status"] == "passed"
    assert "STEP2_AFTER_MUTATION" in outcomes["OneTimeAndOverride (step 2)"]["stdout"]

    # Earlier stage failure prevents Evaluate when and later ordinary steps from running
    work_fail = tmp_path / "run_fail"
    work_fail.mkdir()
    failing_steps = [dict(s) for s in steps]
    failing_steps[1]["run"] = "exit 1"  # Prepare step 1 fails
    outcomes_fail = _run_generated_steps_locally(
        failing_steps,
        work_dir=work_fail,
        job_env=job["env"],
        scripts_dir=out / "scripts",
    )
    assert outcomes_fail["Prepare"]["status"] == "failed"
    assert outcomes_fail["Evaluate when (Skipped)"]["status"] == "skipped"
    assert outcomes_fail["Skipped"]["status"] == "skipped"
    assert outcomes_fail["Evaluate when (OneTimeAndOverride)"]["status"] == "skipped"
    assert outcomes_fail["OneTimeAndOverride"]["status"] == "skipped"

    # Evaluator failure (conflicting env keys) stops downstream ordinary steps
    work_eval_err = tmp_path / "run_eval_err"
    work_eval_err.mkdir()
    outcomes_err = _run_generated_steps_locally(
        steps,
        work_dir=work_eval_err,
        job_env={**job["env"], "flag": "conflict"},
        scripts_dir=out / "scripts",
    )
    assert outcomes_err["Evaluate when (Skipped)"]["status"] == "failed"
    assert outcomes_err["Skipped"]["status"] == "skipped"
    assert outcomes_err["Evaluate when (OneTimeAndOverride)"]["status"] == "skipped"
    assert outcomes_err["OneTimeAndOverride"]["status"] == "skipped"


@pytest.mark.parametrize("condition, expected", [
    ("environment name: 'TARGET', value: 'pipeline_val'", True),
    ("environment name: 'TARGET', value: 'stage_val'", False),
    ("environment name: 'STAGE_ONLY', value: ''", True),
    ("environment name: 'STAGE_ONLY', value: 'visible_in_body'", False),
])
def test_when_excludes_own_stage_environment(tmp_path, monkeypatch, condition, expected):
    monkeypatch.chdir(tmp_path)
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        f"""pipeline {{
    agent any
    environment {{ TARGET = 'pipeline_val' }}
    stages {{
        stage('Deploy') {{
            environment {{
                TARGET = 'stage_val'
                STAGE_ONLY = 'visible_in_body'
            }}
            when {{ {condition} }}
            steps {{ sh 'test "$TARGET" = stage_val && test "$STAGE_ONLY" = visible_in_body' }}
        }}
    }}
}}
""", encoding="utf-8")
    out = Path("out")
    assert main(["convert", str(jf), "--output", str(out)]) == 0
    job = yaml.safe_load((out / "workflow.yml").read_text())["jobs"]["migrated-pipeline"]
    steps = job["steps"]
    assert "env" not in steps[1]
    assert steps[2]["env"] == {"TARGET": "stage_val", "STAGE_ONLY": "visible_in_body"}
    outcomes = _run_generated_steps_locally(
        steps, work_dir=tmp_path / "run", job_env=job["env"], scripts_dir=out / "scripts"
    )
    assert outcomes["Evaluate when (Deploy)"]["outputs"]["run"] == str(expected).lower()
    assert outcomes["Deploy"]["status"] == ("passed" if expected else "skipped")


# ---------------------------------------------------------------------------
# 3. Parallel, matrix inner stages, helpers, credentials, stash & actionlint
# ---------------------------------------------------------------------------


def test_parallel_and_matrix_inner_stage_gating_and_actionlint(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        """pipeline {
    agent any
    stages {
        stage('Seed') {
            steps {
                sh 'echo seed > seed.txt'
                stash name: 'seed', includes: 'seed.txt'
            }
        }
        stage('Fanout') {
            parallel {
                stage('BranchA') {
                    when { environment name: 'RUN_A', value: 'yes' }
                    environment { RUN_A = 'yes' }
                    steps { sh 'echo branch-a' }
                }
                stage('BranchB') {
                    steps { sh 'echo branch-b' }
                }
            }
        }
        stage('MatrixBuild') {
            matrix {
                axes {
                    axis { name 'TARGET'; values 'linux', 'mac' }
                }
                stages {
                    stage('OnlyLinux') {
                        when { environment name: 'TARGET', value: 'linux' }
                        environment { INNER_ONLY = 'body' }
                        steps {
                            unstash 'seed'
                            sh 'echo linux-only'
                        }
                    }
                    stage('AlwaysCell') {
                        when { not { environment name: 'SKIP_ALL', value: '1' } }
                        steps {
                            sh 'echo always-cell'
                        }
                    }
                }
            }
        }
        stage('Final') {
            steps { sh 'echo final' }
        }
    }
}
""",
        encoding="utf-8",
    )
    contract = tmp_path / "ws.json"
    contract.write_text(
        json.dumps({
            "schema_version": 1,
            "isolated_jobs_acknowledged": True,
            "jobs": {
                "seed": {"produces_stashes": ["seed"], "consumes_stashes": []},
                "fanout-brancha": {"produces_stashes": [], "consumes_stashes": []},
                "fanout-branchb": {"produces_stashes": [], "consumes_stashes": []},
                "matrixbuild": {"produces_stashes": [], "consumes_stashes": ["seed"]},
                "final": {"produces_stashes": [], "consumes_stashes": []},
            },
        }),
        encoding="utf-8",
    )
    out = Path("out")
    assert main(["convert", str(jf), "--workspace-contract", str(contract), "--output", str(out)]) == 0
    wf = yaml.safe_load((out / "workflow.yml").read_text(encoding="utf-8"))

    # Parallel branch A has step-level gating, not job-level if: false
    branch_a = wf["jobs"]["fanout-brancha"]
    assert "if" not in branch_a
    assert branch_a["steps"][0]["name"] == "Checkout source (implicit)"
    assert "if" not in branch_a["steps"][0]
    assert branch_a["steps"][1]["id"] == "pb_when_brancha"
    assert "env" not in branch_a["steps"][1]
    assert branch_a["steps"][2]["env"]["RUN_A"] == "yes"
    assert branch_a["steps"][2]["if"] == "steps.pb_when_brancha.outputs.run == 'true'"

    # Downstream matrix & final jobs preserve needs: without job-level if:
    matrix_job = wf["jobs"]["matrixbuild"]
    assert "if" not in matrix_job
    m_steps = matrix_job["steps"]
    assert "env" not in next(s for s in m_steps if s.get("id") == "pb_when_onlylinux")
    # Both Download stash seed AND OnlyLinux unstash step must be gated by pb_when_onlylinux
    dl_step = next(s for s in m_steps if s["name"] == "Download stash seed")
    unstash_step = next(s for s in m_steps if s["name"] == "OnlyLinux")
    sh_step = next(s for s in m_steps if s["name"] == "OnlyLinux (step 2)")
    assert dl_step["if"] == "steps.pb_when_onlylinux.outputs.run == 'true'"
    assert unstash_step["if"] == "steps.pb_when_onlylinux.outputs.run == 'true'"
    assert sh_step["if"] == "steps.pb_when_onlylinux.outputs.run == 'true'"

    # Second inner stage has its own evaluator and step gate
    always_eval = next(s for s in m_steps if s["name"] == "Evaluate when (AlwaysCell)")
    always_sh = next(s for s in m_steps if s["name"] == "AlwaysCell")
    assert always_eval["id"] == "pb_when_alwayscell"
    assert always_sh["if"] == "steps.pb_when_alwayscell.outputs.run == 'true'"

    # Remove pipebridge stash keeps if: always()
    cleanup = next(s for s in m_steps if s["name"] == "Remove pipebridge stash")
    assert cleanup["if"] == "always()"

    # Execute matrix steps locally for TARGET=mac: OnlyLinux skipped, AlwaysCell runs!
    work_mac = tmp_path / "run_mac"
    work_mac.mkdir()
    outcomes_mac = _run_generated_steps_locally(
        m_steps,
        work_dir=work_mac,
        job_env={"TARGET": "mac"},
        scripts_dir=out / "scripts",
    )
    assert outcomes_mac["Evaluate when (OnlyLinux)"]["outputs"]["run"] == "false"
    assert outcomes_mac["Download stash seed"]["status"] == "skipped"
    assert outcomes_mac["OnlyLinux"]["status"] == "skipped"
    assert outcomes_mac["OnlyLinux (step 2)"]["status"] == "skipped"
    assert outcomes_mac["Evaluate when (AlwaysCell)"]["outputs"]["run"] == "true"
    assert outcomes_mac["AlwaysCell"]["status"] == "passed"
    assert outcomes_mac["Remove pipebridge stash"]["status"] == "passed"

    # actionlint check when available
    rep = json.loads((out / "migration-report.json").read_text(encoding="utf-8"))
    if rep["validation"]["actionlint"]["available"]:
        assert rep["validation"]["actionlint"]["ok"] is True


def test_helpers_credentials_explicit_checkout_and_same_stage_stash(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    lib_dir = tmp_path / "my-lib"
    (lib_dir / "vars").mkdir(parents=True)
    (lib_dir / "vars" / "greet.groovy").write_text("def call(who) { echo \"hi ${who}\" }\n", encoding="utf-8")
    lib_map = tmp_path / "lib-map.json"
    lib_map.write_text(json.dumps({"schema_version": 1, "libraries": {"my-lib": {"path": "my-lib"}}}), encoding="utf-8")
    cred_map = tmp_path / "cred-map.json"
    cred_map.write_text(json.dumps({"schema_version": 1, "credentials": {"tok": {"secret": "GH_TOK"}}}), encoding="utf-8")

    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        """@Library('my-lib') _
pipeline {
    agent any
    stages {
        stage('Deploy') {
            when { environment name: 'DEPLOY', value: 'yes' }
            environment {
                NON_SECRET = 'visible'
            }
            steps {
                checkout scm
                greet('world')
                postStep('arg1')
                withCredentials([string(credentialsId: 'tok', variable: 'TOK')]) {
                    sh 'echo "with secret"'
                }
                stash name: 'local-art', includes: 'out.txt'
                unstash 'local-art'
            }
        }
    }
}
def postStep(x) {
    echo "post ${x}"
}
""",
        encoding="utf-8",
    )
    out = Path("out")

    # Without --secrets-ready -> exit 2 (PB-CRED-SETUP), job disabled
    assert main([
        "convert", str(jf),
        "--library-map", str(lib_map),
        "--credential-map", str(cred_map),
        "--output", str(out),
    ]) == 2
    rep_no_ready = json.loads((out / "migration-report.json").read_text(encoding="utf-8"))
    assert PB_CRED_SETUP in rep_no_ready["blockers"]

    # With --secrets-ready -> exit 0
    assert main([
        "convert", str(jf),
        "--library-map", str(lib_map),
        "--credential-map", str(cred_map),
        "--secrets-ready",
        "--force",
        "--output", str(out),
    ]) == 0
    wf = yaml.safe_load((out / "workflow.yml").read_text(encoding="utf-8"))
    steps = wf["jobs"]["migrated-pipeline"]["steps"]

    # Implicit checkout ungated
    assert steps[0]["name"] == "Checkout source (implicit)"
    assert "if" not in steps[0]

    # Evaluator excludes own stage environment and credential bindings
    eval_step = steps[1]
    assert eval_step["name"] == "Evaluate when (Deploy)"
    assert "env" not in eval_step
    assert steps[2]["env"]["NON_SECRET"] == "visible"
    assert "secrets." not in json.dumps(eval_step)

    # Every owned step (explicit checkout scm, lib helper, postlude helper, cred step, stash, unstash)
    # is gated by steps.pb_when_deploy.outputs.run == 'true'
    gate = "steps.pb_when_deploy.outputs.run == 'true'"
    for owned in steps[2:-1]:
        assert owned["if"] == gate, f"Step {owned['name']} missing gate"

    # Cleanup keeps if: always()
    assert steps[-1]["name"] == "Remove pipebridge stash"
    assert steps[-1]["if"] == "always()"


# ---------------------------------------------------------------------------
# 4. Step ID collisions, overwrite/rollback, tools+when, coverage & reporting
# ---------------------------------------------------------------------------


def test_step_id_collisions_repeated_same_line_and_overwrite_rollback(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        """pipeline {
    agent any
    stages {
        stage('Deploy') { when { environment name: 'A', value: '1' } steps { sh 'echo 1' } } stage('Deploy') { when { environment name: 'A', value: '2' } steps { sh 'echo 2' } }
        stage('Deploy-1') { when { environment name: 'A', value: '3' } steps { sh 'echo 3' } }
        stage('Deploy 1') { when { environment name: 'A', value: '4' } steps { sh 'echo 4' } }
        stage('🚀') { when { environment name: 'A', value: '5' } steps { sh 'echo 5' } }
    }
}
""",
        encoding="utf-8",
    )
    out = Path("out")
    assert main(["convert", str(jf), "--output", str(out)]) == 0
    wf = yaml.safe_load((out / "workflow.yml").read_text(encoding="utf-8"))
    eval_ids = [s["id"] for s in wf["jobs"]["migrated-pipeline"]["steps"] if "id" in s]
    assert len(eval_ids) == 5
    assert len(set(eval_ids)) == 5
    assert eval_ids == [
        "pb_when_deploy",
        "pb_when_deploy_2",
        "pb_when_deploy_1",
        "pb_when_deploy_1_2",
        "pb_when_stage",
    ]

    # Overwrite refusal includes scripts/pipebridge_when.py
    assert main(["convert", str(jf), "--output", str(out)]) == 1
    assert main(["convert", str(jf), "--output", str(out), "--force"]) == 0

    # Rollback when staging fails on scripts/pipebridge_when.py preserves pre-existing files
    sentinel = out / "scripts" / "pipebridge_when.py"
    sentinel.write_text("# pre-existing\n", encoding="utf-8")
    real_write_text = Path.write_text

    def fail_on_when_tmp(self: Path, data: str, *args, **kwargs):
        if self.name.startswith(".pipebridge_when.py."):
            raise OSError("simulated disk full")
        return real_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_on_when_tmp)
    assert main(["convert", str(jf), "--output", str(out), "--force"]) == 1
    assert sentinel.read_text(encoding="utf-8") == "# pre-existing\n"


def test_tools_plus_when_stays_blocked_and_discovery_coverage_honest(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        """pipeline {
    agent any
    tools { maven 'M3' }
    stages {
        stage('Build') {
            when { environment name: 'RUN', value: '1' }
            steps { sh 'mvn test' }
        }
        stage('BadWhen') {
            when { branch 'main' }
            steps { sh 'echo nope' }
        }
    }
}
""",
        encoding="utf-8",
    )
    out = Path("out")
    assert main(["convert", str(jf), "--output", str(out)]) == 2
    wf = (out / "workflow.yml").read_text(encoding="utf-8")
    assert "if: false" in wf
    rep = json.loads((out / "migration-report.json").read_text(encoding="utf-8"))
    assert PB_TOOLS in rep["blockers"]
    assert PB_WHEN in rep["blockers"]

    # Discovery coverage is incomplete when unsupported when (PB-WHEN) is present
    from pipebridge.analysis import analyze_source

    res_bad = analyze_source(jf.read_text(encoding="utf-8"), source_path=str(jf))
    disc = DiscoveryInventoryResult(
        jenkins_url="https://jenkins.example",
        jenkins_job=None,
        folder_context_searched=False,
        lookup_coverage="complete",
        contexts_queried=(),
        records=(),
        has_provider_limitation=False,
    )
    artifacts = build_credential_discovery_artifacts(
        discovery=disc,
        source_findings=res_bad.findings,
    )
    assert artifacts.report_json["source_inventory_coverage"] == "incomplete"


def _nested_not_body(not_levels: int, leaf: str = "environment name: 'A', value: '1'") -> str:
    body = leaf
    for _ in range(not_levels):
        body = f"not {{ {body} }}"
    return body


def test_implicit_conjunction_depth_alignment_and_actual_command_execution(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)

    # 1) Implicit conjunction with a depth-19 child -> total serialized AST depth 20 -> allowed & runs
    inner_19 = _nested_not_body(18)  # 18 nots + 1 env = depth 19
    jf_ok = tmp_path / "ok.Jenkinsfile"
    jf_ok.write_text(
        f"""pipeline {{
    agent any
    stages {{
        stage('Depth20Implicit') {{
            when {{
                {inner_19}
                environment name: 'EXTRA', value: 'yes'
            }}
            steps {{ sh 'echo ok' }}
        }}
    }}
}}
""",
        encoding="utf-8",
    )
    out_ok = Path("out_ok")
    assert main(["convert", str(jf_ok), "--output", str(out_ok)]) == 0
    wf_ok = yaml.safe_load((out_ok / "workflow.yml").read_text(encoding="utf-8"))
    eval_step = next(
        s for s in wf_ok["jobs"]["migrated-pipeline"]["steps"]
        if s["name"] == "Evaluate when (Depth20Implicit)"
    )
    # Execute the actual emitted bash command directly
    gh_out = tmp_path / "gh_out_depth20.txt"
    proc = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", eval_step["run"]],
        cwd=tmp_path,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GITHUB_OUTPUT": str(gh_out),
            "A": "1",
            "EXTRA": "yes",
        },
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert gh_out.read_text(encoding="utf-8") == "run=true\n"

    # 2) Implicit conjunction with a depth-20 child -> total serialized AST depth 21 -> PB-WHEN blocker
    inner_20 = _nested_not_body(19)  # 19 nots + 1 env = depth 20
    jf_bad = tmp_path / "bad.Jenkinsfile"
    jf_bad.write_text(
        f"""pipeline {{
    agent any
    stages {{
        stage('Depth21Implicit') {{
            when {{
                {inner_20}
                environment name: 'EXTRA', value: 'yes'
            }}
            steps {{ sh 'echo nope' }}
        }}
    }}
}}
""",
        encoding="utf-8",
    )
    out_bad = Path("out_bad")
    assert main(["convert", str(jf_bad), "--output", str(out_bad)]) == 2
    rep_bad = json.loads((out_bad / "migration-report.json").read_text(encoding="utf-8"))
    assert PB_WHEN in rep_bad["blockers"]
    assert "if: false" in (out_bad / "workflow.yml").read_text(encoding="utf-8")
    assert not (out_bad / "scripts" / "pipebridge_when.py").exists()


def test_when_ast_node_and_byte_boundaries_blocked_before_enablement(
    tmp_path: Path, monkeypatch
):
    from pipebridge.model import Span, WhenAllOf, WhenEnv
    from pipebridge.wheneval import (
        MAX_WHEN_AST_BYTES,
        MAX_WHEN_AST_NODES,
        WHEN_HELPER_SOURCE,
        validate_when_execution_bounds,
    )

    monkeypatch.chdir(tmp_path)

    # 1) Byte boundary: exact MAX_WHEN_AST_BYTES (65,536) succeeds and executes emitted command
    # {"op":"env","name":"K","value":""} is 33 bytes
    prefix_len = len('{"op":"env","name":"K","value":""}')
    exact_val = "x" * (MAX_WHEN_AST_BYTES - prefix_len)
    jf_exact = tmp_path / "exact.Jenkinsfile"
    jf_exact.write_text(
        f"""pipeline {{
    agent any
    stages {{
        stage('ExactBytes') {{
            when {{ environment name: 'K', value: '{exact_val}' }}
            steps {{ sh 'echo ok' }}
        }}
    }}
}}
""",
        encoding="utf-8",
    )
    out_exact = Path("out_exact")
    assert main(["convert", str(jf_exact), "--output", str(out_exact)]) == 0
    wf_exact = yaml.safe_load((out_exact / "workflow.yml").read_text(encoding="utf-8"))
    eval_step = next(
        s for s in wf_exact["jobs"]["migrated-pipeline"]["steps"]
        if s["name"] == "Evaluate when (ExactBytes)"
    )
    gh_out = tmp_path / "gh_out_exact.txt"
    proc = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", eval_step["run"]],
        cwd=tmp_path,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GITHUB_OUTPUT": str(gh_out),
            "K": exact_val,
        },
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert gh_out.read_text(encoding="utf-8") == "run=true\n"

    # 2) Byte boundary + 1 (65,537 bytes): conversion produces PB-WHEN blocker and disabled workflow
    over_val = "x" * (MAX_WHEN_AST_BYTES - prefix_len + 1)
    jf_over = tmp_path / "over.Jenkinsfile"
    jf_over.write_text(
        f"""pipeline {{
    agent any
    stages {{
        stage('OverBytes') {{
            when {{ environment name: 'K', value: '{over_val}' }}
            steps {{ sh 'echo nope' }}
        }}
    }}
}}
""",
        encoding="utf-8",
    )
    out_over = Path("out_over")
    assert main(["convert", str(jf_over), "--output", str(out_over)]) == 2
    rep_over = json.loads((out_over / "migration-report.json").read_text(encoding="utf-8"))
    assert PB_WHEN in rep_over["blockers"]
    assert "if: false" in (out_over / "workflow.yml").read_text(encoding="utf-8")
    assert not (out_over / "scripts" / "pipebridge_when.py").exists()

    # 3) Node boundary: 10,000 nodes vs 10,001 nodes in validate_when_execution_bounds and evaluator
    leaf = WhenEnv(name="A", value="1", span=Span(1, 1))
    ast_10k = WhenAllOf(conditions=(leaf,) * (MAX_WHEN_AST_NODES - 1), span=Span(1, 1))
    ast_10k_1 = WhenAllOf(conditions=(leaf,) * MAX_WHEN_AST_NODES, span=Span(1, 1))
    # Node count check triggers on 10,001 nodes even before byte check
    err_10k_1 = validate_when_execution_bounds(ast_10k_1)
    assert err_10k_1 is not None and str(MAX_WHEN_AST_NODES) in err_10k_1
    # 10,000 nodes passes node check (fails byte check only because 10k env nodes > 64 KiB)
    err_10k = validate_when_execution_bounds(ast_10k)
    assert err_10k is not None and str(MAX_WHEN_AST_BYTES) in err_10k

    # Evaluator rejects > MAX_WHEN_AST_NODES directly (loaded from emitted script to avoid OS E2BIG)
    import importlib.util

    eval_script = tmp_path / "pipebridge_when.py"
    eval_script.write_text(WHEN_HELPER_SOURCE, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("pipebridge_when_test", eval_script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    oversized_nodes_json = json.dumps(
        {"op": "allOf", "conditions": [{"op": "env", "name": "A", "value": "1"}] * MAX_WHEN_AST_NODES}
    )
    gh_nodes = tmp_path / "gh_out_nodes.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_nodes))
    monkeypatch.setenv("A", "1")
    rc = mod.main([oversized_nodes_json])
    assert rc != 0
    assert not gh_nodes.exists()
    with pytest.raises(ValueError, match="maximum node count"):
        mod._validate_node(json.loads(oversized_nodes_json), 1, {"nodes": 0})
