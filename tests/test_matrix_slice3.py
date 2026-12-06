"""Tests for Increment 3 Slice 3: matrix YAML lowering, isolation, and execution."""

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
from pipebridge.credentialdiscovery import DiscoveryInventoryResult
from pipebridge.credentialreport import build_credential_discovery_artifacts
from pipebridge.credentials import CredentialMap, MappedSecret
from pipebridge.findings import (
    PB_CRED,
    PB_CRED_MAP,
    PB_CRED_SETUP,
    PB_MATRIX,
    PB_STASH_AMBIGUOUS,
    PB_WORKSPACE_TRANSFER,
)
from pipebridge.librarymap import load_library_map
from pipebridge.validation import run_actionlint
from pipebridge.workflow import generate_workflow
from pipebridge.workspace import JobStashContract, WorkspaceContract, load_workspace_contract


REPO_ROOT = Path(__file__).resolve().parent.parent


def _assert_actionlint(workflow_text: str, tmp_path: Path, *, allow_if_false: bool = False) -> None:
    if shutil.which("actionlint") is None:
        pytest.skip("actionlint not installed")
    wf = tmp_path / "lint-workflow.yml"
    wf.write_text(workflow_text, encoding="utf-8")
    result = run_actionlint(wf)
    if allow_if_false and not result["ok"]:
        errors = result.get("structural_errors") or []
        non_if_false = [e for e in errors if 'constant expression "false" in condition' not in e]
        assert not non_if_false, f"actionlint failed beyond if: false: {result}"
        return
    assert result["ok"] is True, f"actionlint failed: {result}"


def _expand_github_matrix(strategy_matrix: dict) -> list[dict[str, str]]:
    """Expand a parsed YAML strategy.matrix dict exactly as GitHub Actions does."""
    axes = [(k, v) for k, v in strategy_matrix.items() if k != "exclude"]
    excludes = strategy_matrix.get("exclude") or []
    combos: list[dict[str, str]] = [{}]
    for k, vals in axes:
        combos = [{**c, k: v} for c in combos for v in vals]
    return [
        c
        for c in combos
        if not any(all(c.get(ek) == ev for ek, ev in ex.items()) for ex in excludes)
    ]


class TestMatrixYamlLoweringAndExclusions:
    def test_partial_overlapping_multivalue_excludes_and_string_preservation(
        self, tmp_path: Path
    ) -> None:
        src = """pipeline {
    agent any
    stages {
        stage('Cross-Matrix') {
            matrix {
                axes {
                    axis { name 'PY'; values '3.10', 'true', 'false', 'null', '18' }
                    axis { name 'OS'; values 'ubuntu-latest', 'macos-latest', 'windows-latest' }
                }
                excludes {
                    exclude {
                        axis { name 'OS'; values 'windows-latest' }
                    }
                    exclude {
                        axis { name 'PY'; values '3.10', 'null' }
                        axis { name 'OS'; values 'macos-latest' }
                    }
                    exclude {
                        axis { name 'PY'; values '3.10' }
                        axis { name 'OS'; values 'macos-latest' }
                    }
                }
                stages {
                    stage('Test') {
                        steps { sh 'echo "${PY}-${OS}"' }
                    }
                }
            }
        }
    }
}
"""
        contract = WorkspaceContract(
            schema_version=1,
            isolated_jobs_acknowledged=True,
            jobs={"cross-matrix": JobStashContract()},
        )
        analysis = analyze_source(src, workspace_contract=contract)
        assert analysis.conversion_ready is True
        wf = generate_workflow(analysis, output_dir=tmp_path)
        _assert_actionlint(wf, tmp_path)

        parsed = yaml.safe_load(wf)
        job = parsed["jobs"]["cross-matrix"]
        assert job["runs-on"] == "ubuntu-latest"
        assert job["strategy"]["fail-fast"] is False
        mat = job["strategy"]["matrix"]
        assert mat["PY"] == ["3.10", "true", "false", "null", "18"]
        assert all(isinstance(v, str) for v in mat["PY"])
        assert mat["OS"] == ["ubuntu-latest", "macos-latest", "windows-latest"]
        # Deduplicated: windows-latest (1) + 3.10/macos-latest + null/macos-latest = 3
        assert mat["exclude"] == [
            {"OS": "windows-latest"},
            {"PY": "3.10", "OS": "macos-latest"},
            {"PY": "null", "OS": "macos-latest"},
        ]
        # Verify exact surviving coordinate set matches MatrixSpec
        expanded = _expand_github_matrix(mat)
        expected = [c.coordinates for c in analysis.job_graph.jobs[0].matrix.cells]
        assert expanded == expected
        assert job["env"] == {
            "PY": "${{ matrix.PY }}",
            "OS": "${{ matrix.OS }}",
        }

    def test_scalar_looking_axis_names_quoted_in_matrix_excludes_and_env(
        self, tmp_path: Path
    ) -> None:
        src = """pipeline {
    agent any
    stages {
        stage('ScalarKeys') {
            matrix {
                axes {
                    axis { name 'null'; values 'a', 'b' }
                    axis { name 'true'; values 'x', 'y' }
                    axis { name 'on'; values '1', '2' }
                }
                excludes {
                    exclude {
                        axis { name 'null'; values 'b' }
                        axis { name 'on'; values '2' }
                    }
                }
                stages {
                    stage('Run') {
                        steps { sh 'echo ok' }
                    }
                }
            }
        }
    }
}
"""
        contract = WorkspaceContract(
            schema_version=1,
            isolated_jobs_acknowledged=True,
            jobs={"scalarkeys": JobStashContract()},
        )
        analysis = analyze_source(src, workspace_contract=contract)
        assert analysis.conversion_ready is True
        wf = generate_workflow(analysis, output_dir=tmp_path)
        _assert_actionlint(wf, tmp_path)

        parsed = yaml.safe_load(wf)
        job = parsed["jobs"]["scalarkeys"]
        mat = job["strategy"]["matrix"]
        assert all(isinstance(k, str) for k in mat.keys())
        assert mat["null"] == ["a", "b"]
        assert mat["true"] == ["x", "y"]
        assert mat["on"] == ["1", "2"]
        assert mat["exclude"] == [{"null": "b", "on": "2"}]
        assert all(isinstance(k, str) for ex in mat["exclude"] for k in ex.keys())
        assert job["env"] == {
            "null": "${{ matrix.null }}",
            "true": "${{ matrix.true }}",
            "on": "${{ matrix.on }}",
        }
        assert all(isinstance(k, str) for k in job["env"].keys())
        assert _expand_github_matrix(mat) == [
            c.coordinates for c in analysis.job_graph.jobs[0].matrix.cells
        ]

    @pytest.mark.parametrize(
        ("ff_before", "ff_after", "expected_ff"),
        [
            ("", "", False),
            ("failFast false", "", False),
            ("failFast true", "", True),
            ("", "failFast false", False),
            ("", "failFast true", True),
        ],
    )
    def test_failfast_explicit_and_directive_order(
        self, tmp_path: Path, ff_before: str, ff_after: str, expected_ff: bool
    ) -> None:
        src = f"""pipeline {{
    agent any
    stages {{
        stage('M') {{
            {ff_before}
            matrix {{
                axes {{ axis {{ name 'A'; values '1', '2' }} }}
                stages {{ stage('S') {{ steps {{ sh 'echo 1' }} }} }}
            }}
            {ff_after}
        }}
    }}
}}
"""
        contract = WorkspaceContract(
            schema_version=1,
            isolated_jobs_acknowledged=True,
            jobs={"m": JobStashContract()},
        )
        analysis = analyze_source(src, workspace_contract=contract)
        assert analysis.conversion_ready is True
        wf = generate_workflow(analysis, output_dir=tmp_path)
        _assert_actionlint(wf, tmp_path)
        parsed = yaml.safe_load(wf)
        assert parsed["jobs"]["m"]["strategy"]["fail-fast"] is expected_ff

    def test_invalid_failfast_disables_all_jobs_graph_wide(self, tmp_path: Path) -> None:
        src = """pipeline {
    agent any
    stages {
        stage('Prep') { steps { sh 'echo prep' } }
        stage('M') {
            matrix {
                axes { axis { name 'A'; values '1' } }
                stages { stage('S') { steps { sh 'echo 1' } } }
            }
            failFast "${FF}"
        }
    }
}
"""
        contract = WorkspaceContract(
            schema_version=1,
            isolated_jobs_acknowledged=True,
            jobs={"prep": JobStashContract(), "m": JobStashContract()},
        )
        analysis = analyze_source(src, workspace_contract=contract)
        assert analysis.conversion_blocked is True
        wf = generate_workflow(analysis, output_dir=tmp_path)
        _assert_actionlint(wf, tmp_path, allow_if_false=True)
        parsed = yaml.safe_load(wf)
        assert parsed["jobs"]["prep"]["if"] is False
        assert parsed["jobs"]["m"]["if"] is False


class TestControlledMatrixCellExecutionAndIsolation:
    def test_upstream_fanout_local_stash_isolation_and_cleanup_across_cells(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        src = """pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'mkdir -p dist && echo "shared-bin" > dist/app.txt'
                stash name: 'dist', includes: 'dist/**'
            }
        }
        stage('Matrix') {
            matrix {
                axes { axis { name 'CELL'; values 'c0', 'c1' } }
                stages {
                    stage('Prepare Cell') {
                        steps {
                            unstash 'dist'
                            sh 'echo "${CELL}" > cell-local.txt'
                            stash name: 'cell-local', includes: 'cell-local.txt'
                        }
                    }
                    stage('Verify Cell') {
                        steps {
                            sh 'rm -f cell-local.txt'
                            unstash 'cell-local'
                            sh 'cat dist/app.txt cell-local.txt'
                        }
                    }
                }
            }
        }
    }
}
"""
        contract = WorkspaceContract(
            schema_version=1,
            isolated_jobs_acknowledged=True,
            jobs={
                "build": JobStashContract(produces_stashes=("dist",), consumes_stashes=()),
                "matrix": JobStashContract(produces_stashes=(), consumes_stashes=("dist",)),
            },
        )
        jf = tmp_path / "Jenkinsfile"
        jf.write_text(src, encoding="utf-8")
        ws_file = tmp_path / "ws.json"
        ws_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "isolated_jobs_acknowledged": True,
                    "jobs": {
                        "build": {"produces_stashes": ["dist"], "consumes_stashes": []},
                        "matrix": {"produces_stashes": [], "consumes_stashes": ["dist"]},
                    },
                }
            ),
            encoding="utf-8",
        )
        out_dir = tmp_path / "migration"
        rc = cli_main(
            [
                "convert",
                str(jf),
                "--workspace-contract",
                str(ws_file),
                "--output",
                "migration",
            ]
        )
        assert rc == 0
        wf_text = (out_dir / "workflow.yml").read_text(encoding="utf-8")
        _assert_actionlint(wf_text, tmp_path)

        parsed = yaml.safe_load(wf_text)
        matrix_job = parsed["jobs"]["matrix"]
        # Verify per-cell strategy.job-index scoping in download, env, and cleanup
        dl_step = next(s for s in matrix_job["steps"] if s.get("name") == "Download stash dist")
        assert "${{ strategy.job-index }}" in dl_step["with"]["path"]
        cleanup_step = next(
            s for s in matrix_job["steps"] if s.get("name") == "Remove pipebridge stash"
        )
        assert "${{ strategy.job-index }}" in cleanup_step["env"]["PIPEBRIDGE_STASH_ROOT"]

        # Controlled local execution: shared RUNNER_TEMP across build, cell 0, and cell 1
        runner_temp = tmp_path / "shared-runner-temp"
        runner_temp.mkdir()
        build_ws = tmp_path / "ws-build"
        cell0_ws = tmp_path / "ws-cell0"
        cell1_ws = tmp_path / "ws-cell1"
        for ws in (build_ws, cell0_ws, cell1_ws):
            ws.mkdir()
            shutil.copytree(out_dir / "scripts", ws / "migration" / "scripts")

        def sub_root(expr: str, job_id: str, job_idx: str | None) -> str:
            res = (
                expr.replace("${{ runner.temp }}", str(runner_temp))
                .replace("${{ github.run_id }}", "101")
                .replace("${{ github.run_attempt }}", "1")
                .replace("${{ github.job }}", job_id)
            )
            if job_idx is not None:
                res = res.replace("${{ strategy.job-index }}", job_idx)
            return res

        # 1. Run Build job stash --archive
        build_stash_step = next(
            s for s in parsed["jobs"]["build"]["steps"] if "pipebridge_stash.py" in s.get("run", "")
        )
        subprocess.run(
            ["bash", "-eo", "pipefail", "-c", "mkdir -p dist && echo 'shared-bin' > dist/app.txt"],
            cwd=build_ws,
            check=True,
        )
        build_env = {
            **os.environ,
            "GITHUB_WORKSPACE": str(build_ws),
            "RUNNER_TEMP": str(runner_temp),
            "PIPEBRIDGE_STASH_ROOT": sub_root(
                build_stash_step["env"]["PIPEBRIDGE_STASH_ROOT"], "build", None
            ),
        }
        subprocess.run(["bash", "-eo", "pipefail", "-c", build_stash_step["run"]], cwd=build_ws, env=build_env, check=True)
        archive_file = Path(build_env["PIPEBRIDGE_STASH_ROOT"]) / "stash-archive" / "dist" / "stash.tar.gz"
        assert archive_file.is_file()

        # 2. Simulate concurrent cell 0 and cell 1 sharing runner_temp
        c0_root = Path(sub_root(cleanup_step["env"]["PIPEBRIDGE_STASH_ROOT"], "matrix", "0"))
        c1_root = Path(sub_root(cleanup_step["env"]["PIPEBRIDGE_STASH_ROOT"], "matrix", "1"))
        assert c0_root != c1_root
        for root in (c0_root, c1_root):
            dl_dir = root / "unstash-archive" / "dist"
            dl_dir.mkdir(parents=True)
            shutil.copy2(archive_file, dl_dir / "stash.tar.gz")

        unstash_dist = next(
            s
            for s in matrix_job["steps"]
            if "pipebridge_unstash.py" in s.get("run", "") and "--archive" in s.get("run", "")
        )
        stash_local = next(
            s for s in matrix_job["steps"] if "pipebridge_stash.py" in s.get("run", "")
        )
        unstash_local = next(
            s
            for s in matrix_job["steps"]
            if "pipebridge_unstash.py" in s.get("run", "") and "--archive" not in s.get("run", "")
        )

        for idx, ws, root, cell_val in [("0", cell0_ws, c0_root, "c0"), ("1", cell1_ws, c1_root, "c1")]:
            env = {
                **os.environ,
                "GITHUB_WORKSPACE": str(ws),
                "RUNNER_TEMP": str(runner_temp),
                "PIPEBRIDGE_STASH_ROOT": str(root),
                "CELL": cell_val,
            }
            subprocess.run(["bash", "-eo", "pipefail", "-c", unstash_dist["run"]], cwd=ws, env=env, check=True)
            subprocess.run(["bash", "-eo", "pipefail", "-c", "echo \"$CELL\" > cell-local.txt"], cwd=ws, env=env, check=True)
            subprocess.run(["bash", "-eo", "pipefail", "-c", stash_local["run"]], cwd=ws, env=env, check=True)
            (ws / "cell-local.txt").unlink()

        # Restore local stash in both cells and verify no cross-cell contamination
        for ws, root, expected_cell in [(cell0_ws, c0_root, "c0\n"), (cell1_ws, c1_root, "c1\n")]:
            env = {
                **os.environ,
                "GITHUB_WORKSPACE": str(ws),
                "RUNNER_TEMP": str(runner_temp),
                "PIPEBRIDGE_STASH_ROOT": str(root),
            }
            subprocess.run(["bash", "-eo", "pipefail", "-c", unstash_local["run"]], cwd=ws, env=env, check=True)
            assert (ws / "dist" / "app.txt").read_text(encoding="utf-8") == "shared-bin\n"
            assert (ws / "cell-local.txt").read_text(encoding="utf-8") == expected_cell

        # 3. Simulate failure in cell 0 + always() cleanup -> cell 0 root removed, cell 1 root preserved
        fail_proc = subprocess.run(["bash", "-eo", "pipefail", "-c", "exit 1"], cwd=cell0_ws, check=False)
        assert fail_proc.returncode == 1
        subprocess.run(
            ["bash", "-eo", "pipefail", "-c", cleanup_step["run"]],
            cwd=cell0_ws,
            env={**os.environ, "RUNNER_TEMP": str(runner_temp), "PIPEBRIDGE_STASH_ROOT": str(c0_root)},
            check=True,
        )
        assert not c0_root.exists()
        assert c1_root.exists()


class TestMatrixEnvCredentialsHelpersAndCompleteness:
    def test_five_tier_env_precedence_and_inner_stage_isolation(self, tmp_path: Path) -> None:
        src = """pipeline {
    agent any
    environment {
        SHARED = 'from-pipeline'
        PIPE_ONLY = 'p'
    }
    stages {
        stage('M') {
            environment {
                SHARED = 'from-enclosing'
                STAGE_ONLY = 's'
            }
            matrix {
                axes { axis { name 'AXIS_V'; values 'v1' } }
                stages {
                    stage('InnerA') {
                        environment {
                            SHARED = 'from-inner-a'
                            ONLY_A = 'a'
                        }
                        steps {
                            withCredentials([string(credentialsId: 'cred-1', variable: 'SHARED')]) {
                                sh 'echo "$SHARED"'
                            }
                        }
                    }
                    stage('InnerB') {
                        steps { sh 'echo "$SHARED"' }
                    }
                }
            }
        }
    }
}
"""
        # Note: SHARED in withCredentials vs InnerA.environment is a stage-env collision (PB-CRED);
        # use distinct cred var CRED_VAR to verify 5-tier precedence cleanly.
        src = src.replace("variable: 'SHARED'", "variable: 'CRED_VAR'")
        contract = WorkspaceContract(
            schema_version=1,
            isolated_jobs_acknowledged=True,
            jobs={"m": JobStashContract()},
        )
        analysis = analyze_source(
            src,
            credential_map=CredentialMap(entries={"cred-1": MappedSecret(secret="MY_SECRET")}),
            secrets_ready=True,
            workspace_contract=contract,
        )
        assert analysis.conversion_ready is True
        wf = generate_workflow(analysis, output_dir=tmp_path)
        _assert_actionlint(wf, tmp_path)
        parsed = yaml.safe_load(wf)
        job = parsed["jobs"]["m"]
        assert job["env"] == {
            "SHARED": "from-enclosing",
            "PIPE_ONLY": "p",
            "STAGE_ONLY": "s",
            "AXIS_V": "${{ matrix.AXIS_V }}",
        }
        step_a = next(s for s in job["steps"] if s["name"] == "InnerA")
        step_b = next(s for s in job["steps"] if s["name"] == "InnerB")
        assert step_a["env"] == {
            "SHARED": "from-inner-a",
            "ONLY_A": "a",
            "CRED_VAR": "${{ secrets.MY_SECRET }}",
        }
        assert "env" not in step_b

    def test_library_and_postlude_helper_execution_in_matrix(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        lib_dir = tmp_path / "lib"
        (lib_dir / "vars").mkdir(parents=True)
        (lib_dir / "vars" / "greetStep.groovy").write_text(
            "def call(String target) {\n"
            "  withCredentials([string(credentialsId: 'lib-cred', variable: 'LIB_TOK')]) {\n"
            "    sh \"echo ${target}\"\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        map_file = tmp_path / "library-map.json"
        map_file.write_text(
            json.dumps({"schema_version": 1, "libraries": {"helpers": {"path": "lib"}}}),
            encoding="utf-8",
        )
        src = """@Library('helpers@main') _
pipeline {
    agent any
    stages {
        stage('M') {
            matrix {
                axes { axis { name 'OS'; values 'linux' } }
                stages {
                    stage('Helpers') {
                        steps {
                            greetStep('world')
                            localHelper()
                        }
                    }
                }
            }
        }
    }
}
def localHelper() {
    withCredentials([string(credentialsId: 'post-cred', variable: 'POST_TOK')]) {
        sh 'echo postlude'
    }
}
"""
        contract = WorkspaceContract(
            schema_version=1,
            isolated_jobs_acknowledged=True,
            jobs={"m": JobStashContract()},
        )
        jf = tmp_path / "Jenkinsfile"
        jf.write_text(src, encoding="utf-8")
        ws_file = tmp_path / "ws.json"
        ws_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "isolated_jobs_acknowledged": True,
                    "jobs": {"m": {"produces_stashes": [], "consumes_stashes": []}},
                }
            ),
            encoding="utf-8",
        )
        cred_file = tmp_path / "cred-map.json"
        cred_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "credentials": {
                        "lib-cred": {"secret": "LIB_SECRET"},
                        "post-cred": {"secret": "POST_SECRET"},
                    },
                }
            ),
            encoding="utf-8",
        )
        out_dir = tmp_path / "out"
        rc = cli_main(
            [
                "convert",
                str(jf),
                "--workspace-contract",
                str(ws_file),
                "--credential-map",
                str(cred_file),
                "--secrets-ready",
                "--library-map",
                str(map_file),
                "--output",
                "out",
            ]
        )
        assert rc == 0
        wf_text = (out_dir / "workflow.yml").read_text(encoding="utf-8")
        _assert_actionlint(wf_text, tmp_path)
        parsed = yaml.safe_load(wf_text)
        steps = parsed["jobs"]["m"]["steps"]
        assert any(s.get("env", {}).get("LIB_TOK") == "${{ secrets.LIB_SECRET }}" for s in steps)
        assert any(s.get("env", {}).get("POST_TOK") == "${{ secrets.POST_SECRET }}" for s in steps)

    def test_discovery_source_completeness_honest_after_gate_removal(self) -> None:
        # Valid matrix whose inner stages were fully parsed -> source_inventory_coverage == complete
        valid_src = (
            REPO_ROOT / "examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile"
        ).read_text(encoding="utf-8")
        ws = load_workspace_contract(
            REPO_ROOT / "examples/parallel-matrix/success/matrix-two-axis.workspace-contract.json"
        )
        a_valid = analyze_source(valid_src, workspace_contract=ws)
        assert a_valid.conversion_ready is True
        art_valid = build_credential_discovery_artifacts(
            DiscoveryInventoryResult(
                jenkins_url="https://jenkins.example",
                jenkins_job=None,
                folder_context_searched=False,
                lookup_coverage="complete",
                contexts_queried=(),
                records=(),
            ),
            source_findings=a_valid.findings,
        )
        assert art_valid.report_json["source_inventory_coverage"] == "complete"

        # Opaque/blocked matrix (e.g. PB-MATRIX-LIMIT or malformed matrix) -> incomplete
        opaque_src = (
            REPO_ROOT / "examples/parallel-matrix/negative/matrix-empty-excludes.Jenkinsfile"
        ).read_text(encoding="utf-8")
        a_opaque = analyze_source(opaque_src)
        art_opaque = build_credential_discovery_artifacts(
            DiscoveryInventoryResult(
                jenkins_url="https://jenkins.example",
                jenkins_job=None,
                folder_context_searched=False,
                lookup_coverage="complete",
                contexts_queried=(),
                records=(),
            ),
            source_findings=a_opaque.findings,
        )
        assert art_opaque.report_json["source_inventory_coverage"] == "incomplete"

    def test_unaffected_sequential_and_parallel_byte_identical(self, tmp_path: Path) -> None:
        seq_src = (REPO_ROOT / "examples/python-build/Jenkinsfile").read_text(encoding="utf-8")
        seq_expected = (REPO_ROOT / "examples/python-build/migration/workflow.yml").read_text(
            encoding="utf-8"
        )
        assert generate_workflow(analyze_source(seq_src)) == seq_expected

        par_jf = REPO_ROOT / "examples/parallel-matrix/success/build-parallel-package.Jenkinsfile"
        par_ws = (
            REPO_ROOT
            / "examples/parallel-matrix/success/build-parallel-package.workspace-contract.json"
        )
        par_analysis = analyze_source(
            par_jf.read_text(encoding="utf-8"),
            workspace_contract=load_workspace_contract(par_ws),
        )
        par_wf = generate_workflow(par_analysis, output_dir=tmp_path)
        assert "strategy:" not in par_wf
        assert "strategy.job-index" not in par_wf
        _assert_actionlint(par_wf, tmp_path)
