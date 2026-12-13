"""End-to-end CLI and fixture promotion tests for Increment 3 Slice 5."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main as cli_main
from pipebridge.findings import (
    PB_AGENT,
    PB_CRED_SETUP,
    PB_INTERP,
    PB_MATRIX,
    PB_MATRIX_LIMIT,
    PB_STASH_AMBIGUOUS,
    PB_WORKSPACE_TRANSFER,
)
from pipebridge.validation import run_actionlint
from pipebridge.workflow import generate_workflow
from pipebridge.workspace import load_workspace_contract


REPO_ROOT = Path(__file__).resolve().parent.parent
MATRIX_DIR = REPO_ROOT / "examples" / "parallel-matrix"


def _assert_actionlint(wf_path: Path, *, allow_if_false: bool = False) -> None:
    if shutil.which("actionlint") is None:
        pytest.skip("actionlint not installed")
    result = run_actionlint(wf_path)
    if allow_if_false and not result["ok"]:
        errors = result.get("structural_errors") or []
        non_if_false = [e for e in errors if 'constant expression "false" in condition' not in e]
        assert not non_if_false, f"actionlint failed beyond if: false: {result}"
        return
    assert result["ok"] is True, f"actionlint failed: {result}"


@pytest.mark.parametrize("omitted_flag", [None, "--enable-stage-post", "--enable-pipeline-post"])
def test_documented_matrix_post_example(tmp_path, omitted_flag):
    example = MATRIX_DIR / "success"
    flags = ("--enable-stage-post", "--enable-pipeline-post")
    args = [
        "convert", str(example / "matrix-post.Jenkinsfile"),
        "--workspace-contract", str(example / "matrix-post.workspace-contract.json"),
        "--output", str(tmp_path),
        *(flag for flag in flags if flag != omitted_flag),
    ]
    assert cli_main(args) == (2 if omitted_flag else 0)
    workflow = tmp_path / "workflow.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]

    if omitted_flag:
        assert set(jobs) == {"prepare", "build"}
        assert all(job["if"] is False for job in jobs.values())
        return

    prepare, build, finalizer = (jobs[job] for job in ("prepare", "build", "pipebridge-finalizer"))
    assert build["needs"] == "prepare"
    assert build["strategy"]["fail-fast"] is False
    assert build["strategy"]["matrix"]["TARGET"] == ["linux", "macos"]
    assert build["steps"][-1]["id"] == "pb_stage_1_cleanup_1"
    assert finalizer["needs"] == ["prepare", "build"]
    upload = prepare["steps"][-1]["with"]
    assert upload["name"] == finalizer["steps"][1]["with"]["name"]
    assert upload["retention-days"] == 1
    assert "summary.txt" in finalizer["steps"][-1]["run"]
    _assert_actionlint(workflow)


class TestPromotedSuccessFixturesE2E:
    def test_matrix_two_axis_e2e_cli_and_committed_outputs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        jf = MATRIX_DIR / "success" / "matrix-two-axis.Jenkinsfile"
        ws = MATRIX_DIR / "success" / "matrix-two-axis.workspace-contract.json"
        committed = MATRIX_DIR / "success" / "matrix-two-axis-migration"

        rc = cli_main(
            ["convert", str(jf), "--workspace-contract", str(ws), "--output", "out"]
        )
        assert rc == 0
        out = tmp_path / "out"
        wf_text = (out / "workflow.yml").read_text(encoding="utf-8")
        assert wf_text == (committed / "workflow.yml").read_text(encoding="utf-8")
        _assert_actionlint(out / "workflow.yml")

        wf = yaml.safe_load(wf_text)
        job = wf["jobs"]["cross-matrix"]
        assert job["strategy"]["fail-fast"] is False
        assert job["strategy"]["matrix"]["NODE_VERSION"] == ["18", "20"]
        assert all(isinstance(v, str) for v in job["strategy"]["matrix"]["NODE_VERSION"])

        rep = json.loads((out / "migration-report.json").read_text(encoding="utf-8"))
        comm_rep = json.loads((committed / "migration-report.json").read_text(encoding="utf-8"))
        assert rep["jobs"] == comm_rep["jobs"]
        assert rep["jobs"][0]["cell_count"] == 3
        assert len(rep["jobs"][0]["matrix_cells"]) == 3

    def test_matrix_fanout_local_stash_e2e_and_isolated_cell_execution(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        jf = MATRIX_DIR / "success" / "matrix-fanout-local-stash.Jenkinsfile"
        ws = MATRIX_DIR / "success" / "matrix-fanout-local-stash.workspace-contract.json"
        committed = MATRIX_DIR / "success" / "matrix-fanout-local-stash-migration"

        rc = cli_main(
            ["convert", str(jf), "--workspace-contract", str(ws), "--output", "out"]
        )
        assert rc == 0
        out = tmp_path / "out"
        _assert_actionlint(out / "workflow.yml")

        wf_text = (out / "workflow.yml").read_text(encoding="utf-8")
        assert wf_text.replace(
            "out/scripts/",
            "examples/parallel-matrix/success/matrix-fanout-local-stash-migration/scripts/",
        ) == (committed / "workflow.yml").read_text(encoding="utf-8")
        for script_name in ("pipebridge_stash.py", "pipebridge_unstash.py"):
            assert (out / "scripts" / script_name).read_bytes() == (
                committed / "scripts" / script_name
            ).read_bytes()

        rep = json.loads((out / "migration-report.json").read_text(encoding="utf-8"))
        comm_rep = json.loads((committed / "migration-report.json").read_text(encoding="utf-8"))
        assert rep["jobs"] == comm_rep["jobs"]
        build_job, matrix_job = rep["jobs"]
        assert build_job["needs"] == []
        assert matrix_job["needs"] == ["build"]
        assert matrix_job["cell_count"] == 5
        assert [c["coordinates"] for c in matrix_job["matrix_cells"]] == [
            {"PY": "3.10", "OS": "ubuntu-latest"},
            {"PY": "3.10", "OS": "macos-latest"},
            {"PY": "true", "OS": "ubuntu-latest"},
            {"PY": "true", "OS": "macos-latest"},
            {"PY": "null", "OS": "ubuntu-latest"},
        ]

        # Controlled local execution of emitted helper commands in simulated cells
        parsed = yaml.safe_load(wf_text)
        runner_temp = tmp_path / "runner-temp"
        runner_temp.mkdir()
        build_ws = tmp_path / "ws-build"
        c0_ws = tmp_path / "ws-c0"
        c1_ws = tmp_path / "ws-c1"
        for d in (build_ws, c0_ws, c1_ws):
            d.mkdir()
            shutil.copytree(out / "scripts", d / "out" / "scripts")

        def sub(expr: str, job_id: str, idx: str | None) -> str:
            res = (
                expr.replace("${{ runner.temp }}", str(runner_temp))
                .replace("${{ github.run_id }}", "55")
                .replace("${{ github.run_attempt }}", "1")
                .replace("${{ github.job }}", job_id)
            )
            return res.replace("${{ strategy.job-index }}", idx) if idx is not None else res

        b_stash = next(s for s in parsed["jobs"]["build"]["steps"] if "pipebridge_stash.py" in s.get("run", ""))
        b_root = sub(b_stash["env"]["PIPEBRIDGE_STASH_ROOT"], "build", None)
        (build_ws / "dist").mkdir()
        (build_ws / "dist" / "app.txt").write_text("artifact-payload\n", encoding="utf-8")
        subprocess.run(
            ["bash", "-eo", "pipefail", "-c", b_stash["run"]],
            cwd=build_ws,
            env={**os.environ, "GITHUB_WORKSPACE": str(build_ws), "RUNNER_TEMP": str(runner_temp), "PIPEBRIDGE_STASH_ROOT": b_root},
            check=True,
        )
        archive = Path(b_root) / "stash-archive" / "dist-bin" / "stash.tar.gz"

        m_steps = parsed["jobs"]["cross-matrix"]["steps"]
        cleanup = next(s for s in m_steps if s.get("name") == "Remove pipebridge stash")
        u_arc = next(s for s in m_steps if "pipebridge_unstash.py" in s.get("run", "") and "--archive" in s.get("run", ""))
        s_loc = next(s for s in m_steps if "pipebridge_stash.py" in s.get("run", ""))
        u_loc = next(s for s in m_steps if "pipebridge_unstash.py" in s.get("run", "") and "--archive" not in s.get("run", ""))

        roots = {}
        for idx, ws, marker in [("0", c0_ws, "c0"), ("1", c1_ws, "c1")]:
            root = Path(sub(cleanup["env"]["PIPEBRIDGE_STASH_ROOT"], "cross-matrix", idx))
            roots[idx] = root
            dl = root / "unstash-archive" / "dist-bin"
            dl.mkdir(parents=True)
            shutil.copy2(archive, dl / "stash.tar.gz")
            env = {**os.environ, "GITHUB_WORKSPACE": str(ws), "RUNNER_TEMP": str(runner_temp), "PIPEBRIDGE_STASH_ROOT": str(root)}
            subprocess.run(["bash", "-eo", "pipefail", "-c", u_arc["run"]], cwd=ws, env=env, check=True)
            (ws / "cell-local.txt").write_text(f"{marker}\n", encoding="utf-8")
            subprocess.run(["bash", "-eo", "pipefail", "-c", s_loc["run"]], cwd=ws, env=env, check=True)
            (ws / "cell-local.txt").unlink()

        for idx, ws, marker in [("0", c0_ws, "c0\n"), ("1", c1_ws, "c1\n")]:
            env = {**os.environ, "GITHUB_WORKSPACE": str(ws), "RUNNER_TEMP": str(runner_temp), "PIPEBRIDGE_STASH_ROOT": str(roots[idx])}
            subprocess.run(["bash", "-eo", "pipefail", "-c", u_loc["run"]], cwd=ws, env=env, check=True)
            assert (ws / "dist" / "app.txt").read_text(encoding="utf-8") == "artifact-payload\n"
            assert (ws / "cell-local.txt").read_text(encoding="utf-8") == marker

        # Verify generated-step failure propagation: a failing generated inner step prevents
        # subsequent non-always() generated steps from running, while always() cleanup still runs
        # and leaves sibling cell temp roots untouched.
        fail_jf = tmp_path / "FailProp.Jenkinsfile"
        fail_jf.write_text(
            """pipeline {
    agent any
    stages {
        stage('Cross-Matrix') {
            matrix {
                axes { axis { name 'CELL'; values 'c0', 'c1' } }
                stages {
                    stage('StepOne') {
                        steps {
                            sh 'echo "ok" > local.txt'
                            stash name: 'cell-tmp', includes: 'local.txt'
                            sh 'false'
                        }
                    }
                    stage('SentinelStage') {
                        steps {
                            sh 'echo "SENTINEL_RAN" > sentinel.txt'
                        }
                    }
                }
            }
        }
    }
}
""",
            encoding="utf-8",
        )
        fail_ws = tmp_path / "fail-ws.json"
        fail_ws.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "isolated_jobs_acknowledged": True,
                    "jobs": {"cross-matrix": {"produces_stashes": [], "consumes_stashes": []}},
                }
            ),
            encoding="utf-8",
        )
        assert (
            cli_main(
                [
                    "convert",
                    str(fail_jf),
                    "--workspace-contract",
                    str(fail_ws),
                    "--output",
                    "fail-out",
                ]
            )
            == 0
        )
        fail_out = tmp_path / "fail-out"
        _assert_actionlint(fail_out / "workflow.yml")
        fail_wf = yaml.safe_load((fail_out / "workflow.yml").read_text(encoding="utf-8"))
        fail_steps = fail_wf["jobs"]["cross-matrix"]["steps"]
        fail_cleanup = next(s for s in fail_steps if s.get("name") == "Remove pipebridge stash")
        f_c0_ws = tmp_path / "fail-c0-ws"
        f_c1_ws = tmp_path / "fail-c1-ws"
        for ws in (f_c0_ws, f_c1_ws):
            ws.mkdir()
            shutil.copytree(fail_out / "scripts", ws / "fail-out" / "scripts")
        f_c0_root = Path(sub(fail_cleanup["env"]["PIPEBRIDGE_STASH_ROOT"], "cross-matrix", "0"))
        f_c1_root = Path(sub(fail_cleanup["env"]["PIPEBRIDGE_STASH_ROOT"], "cross-matrix", "1"))
        (f_c1_root / "local" / "cell-tmp").mkdir(parents=True)
        (f_c1_root / "local" / "cell-tmp" / "local.txt").write_text("sibling\n", encoding="utf-8")

        # Execute generated steps for Cell 0 following GitHub Actions step-failure semantics:
        # stop normal steps on first non-zero exit, then execute steps with if == "always()".
        step_failed = False
        ran_steps: list[str] = []
        for step in fail_steps:
            cond = step.get("if")
            if "run" not in step:
                continue
            if step_failed and cond != "always()":
                continue
            ran_steps.append(step["name"])
            step_env = {
                **os.environ,
                "GITHUB_WORKSPACE": str(f_c0_ws),
                "RUNNER_TEMP": str(runner_temp),
                **{
                    k: (str(f_c0_root) if k == "PIPEBRIDGE_STASH_ROOT" else str(v))
                    for k, v in (step.get("env") or {}).items()
                },
            }
            proc = subprocess.run(
                ["bash", "-eo", "pipefail", "-c", step["run"]],
                cwd=f_c0_ws,
                env=step_env,
                check=False,
            )
            if proc.returncode != 0 and not step.get("continue-on-error"):
                step_failed = True

        assert step_failed is True
        assert "SentinelStage" not in ran_steps
        assert "Remove pipebridge stash" in ran_steps
        assert not (f_c0_ws / "sentinel.txt").exists()
        assert not f_c0_root.exists()
        assert (f_c1_root / "local" / "cell-tmp" / "local.txt").read_text(encoding="utf-8") == "sibling\n"


class TestNegativeFixturesContractsAndOverwrite:
    @pytest.mark.parametrize(
        ("filename", "expected_codes"),
        [
            ("matrix-dynamic-groovy.Jenkinsfile", {PB_INTERP, PB_MATRIX}),
            ("matrix-reserved-axis.Jenkinsfile", {PB_MATRIX}),
            ("matrix-duplicate-axis.Jenkinsfile", {PB_MATRIX}),
            ("matrix-invalid-exclude.Jenkinsfile", {PB_MATRIX}),
            ("matrix-empty-excludes.Jenkinsfile", {PB_MATRIX_LIMIT}),
            ("matrix-oversized.Jenkinsfile", {PB_MATRIX_LIMIT}),
            ("matrix-nested-unsupported.Jenkinsfile", {PB_AGENT}),
            ("matrix-credential-collision.Jenkinsfile", {PB_MATRIX}),
            ("matrix-downstream-stash.Jenkinsfile", {PB_STASH_AMBIGUOUS}),
        ],
    )
    def test_negative_matrix_fixtures_exit_2_and_disable_all_jobs(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        filename: str,
        expected_codes: set[str],
    ) -> None:
        monkeypatch.chdir(tmp_path)
        jf = MATRIX_DIR / "negative" / filename
        out = tmp_path / "out"
        rc = cli_main(["convert", str(jf), "--output", "out"])
        assert rc == 2
        rep = json.loads((out / "migration-report.json").read_text(encoding="utf-8"))
        codes = {f["code"] for f in rep["findings"]}
        assert expected_codes.issubset(codes)
        _assert_actionlint(out / "workflow.yml", allow_if_false=True)
        wf = yaml.safe_load((out / "workflow.yml").read_text(encoding="utf-8"))
        assert wf["jobs"]
        for job in wf["jobs"].values():
            assert job.get("if") is False

    def test_missing_mismatched_contracts_and_credential_setup_gating(self, tmp_path: Path) -> None:
        jf = MATRIX_DIR / "success" / "matrix-two-axis.Jenkinsfile"
        rc_missing = cli_main(["convert", str(jf), "--output", str(tmp_path / "m1")])
        assert rc_missing == 2
        rep1 = json.loads((tmp_path / "m1" / "migration-report.json").read_text(encoding="utf-8"))
        assert any(f["code"] == PB_WORKSPACE_TRANSFER for f in rep1["findings"])

        bad_ws = tmp_path / "bad-ws.json"
        bad_ws.write_text(
            json.dumps({"schema_version": 1, "isolated_jobs_acknowledged": True, "jobs": {"wrong": {"produces_stashes": [], "consumes_stashes": []}}}),
            encoding="utf-8",
        )
        rc_bad = cli_main(["convert", str(jf), "--workspace-contract", str(bad_ws), "--output", str(tmp_path / "m2")])
        assert rc_bad == 2
        rep2 = json.loads((tmp_path / "m2" / "migration-report.json").read_text(encoding="utf-8"))
        assert any(f["code"] == PB_WORKSPACE_TRANSFER for f in rep2["findings"])

        cred_jf = tmp_path / "CredMatrix.Jenkinsfile"
        cred_jf.write_text(
            """pipeline {
    agent any
    stages {
        stage('M') {
            matrix {
                axes { axis { name 'OS'; values 'linux' } }
                stages {
                    stage('S') {
                        steps {
                            withCredentials([string(credentialsId: 'tok', variable: 'API_TOK')]) {
                                sh 'echo ok'
                            }
                        }
                    }
                }
            }
        }
    }
}
""",
            encoding="utf-8",
        )
        ws = tmp_path / "ws.json"
        ws.write_text(
            json.dumps({"schema_version": 1, "isolated_jobs_acknowledged": True, "jobs": {"m": {"produces_stashes": [], "consumes_stashes": []}}}),
            encoding="utf-8",
        )
        cmap = tmp_path / "cmap.json"
        cmap.write_text(json.dumps({"schema_version": 1, "credentials": {"tok": {"secret": "MY_TOK"}}}), encoding="utf-8")
        rc_no_ready = cli_main(["convert", str(cred_jf), "--workspace-contract", str(ws), "--credential-map", str(cmap), "--output", str(tmp_path / "c1")])
        assert rc_no_ready == 2
        rep_c = json.loads((tmp_path / "c1" / "migration-report.json").read_text(encoding="utf-8"))
        assert any(f["code"] == PB_CRED_SETUP for f in rep_c["findings"])

        rc_ready = cli_main(["convert", str(cred_jf), "--workspace-contract", str(ws), "--credential-map", str(cmap), "--secrets-ready", "--output", str(tmp_path / "c2")])
        assert rc_ready == 0

    def test_overwrite_refusal_and_force_for_generated_scripts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        jf = MATRIX_DIR / "success" / "matrix-fanout-local-stash.Jenkinsfile"
        ws = MATRIX_DIR / "success" / "matrix-fanout-local-stash.workspace-contract.json"
        assert cli_main(["convert", str(jf), "--workspace-contract", str(ws), "--output", "out"]) == 0
        # Second run without --force must refuse to overwrite
        assert cli_main(["convert", str(jf), "--workspace-contract", str(ws), "--output", "out"]) == 1
        # With --force it succeeds
        assert cli_main(["convert", str(jf), "--workspace-contract", str(ws), "--output", "out", "--force"]) == 0

    def test_unaffected_sequential_and_parallel_byte_identical(self, tmp_path: Path) -> None:
        seq_src = (REPO_ROOT / "examples/python-build/Jenkinsfile").read_text(encoding="utf-8")
        assert generate_workflow(analyze_source(seq_src)) == (
            REPO_ROOT / "examples/python-build/migration/workflow.yml"
        ).read_text(encoding="utf-8")

        par_jf = MATRIX_DIR / "success" / "build-parallel-package.Jenkinsfile"
        par_ws = MATRIX_DIR / "success" / "build-parallel-package.workspace-contract.json"
        par_wf = generate_workflow(
            analyze_source(par_jf.read_text(encoding="utf-8"), workspace_contract=load_workspace_contract(par_ws)),
            output_dir=tmp_path,
        )
        assert "strategy:" not in par_wf
        assert "strategy.job-index" not in par_wf

    def test_validator_lint_workflow_rejects_nonzero_exit_with_empty_stdout(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import importlib.util

        script_path = REPO_ROOT / "scripts" / "validate-parallel-matrix-examples.py"
        spec = importlib.util.spec_from_file_location("validate_matrix_examples", script_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        wf = tmp_path / "workflow.yml"
        wf.write_text("jobs: {}\n", encoding="utf-8")
        monkeypatch.setattr(mod.shutil, "which", lambda _name: "/usr/bin/actionlint")

        # Nonzero exit with empty stdout and stderr error must fail
        monkeypatch.setattr(
            mod.subprocess,
            "run",
            lambda *a, **kw: subprocess.CompletedProcess(
                args=a[0], returncode=1, stdout="", stderr="operational error"
            ),
        )
        with pytest.raises(SystemExit, match="FAILED"):
            mod._lint_workflow("neg", wf, allow_if_false=True)

        # Unexpected operational exit code (e.g. 2) must fail even with diagnostic JSON
        monkeypatch.setattr(
            mod.subprocess,
            "run",
            lambda *a, **kw: subprocess.CompletedProcess(
                args=a[0],
                returncode=2,
                stdout='[{"kind": "if-cond", "message": "constant expression \\"false\\" in condition"}]',
                stderr="",
            ),
        )
        with pytest.raises(SystemExit, match="FAILED"):
            mod._lint_workflow("neg", wf, allow_if_false=True)

        # Empty JSON list on exit 1 must also fail
        monkeypatch.setattr(
            mod.subprocess,
            "run",
            lambda *a, **kw: subprocess.CompletedProcess(
                args=a[0], returncode=1, stdout="[]", stderr=""
            ),
        )
        with pytest.raises(SystemExit, match="FAILED"):
            mod._lint_workflow("neg", wf, allow_if_false=True)
