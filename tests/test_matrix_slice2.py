"""Tests for Increment 3 Slice 2: matrix job graph, collisions, stashes, and contracts."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from pipebridge.analysis import analyze_source
from pipebridge.cli import main as cli_main
from pipebridge.credentials import CredentialMap, MappedSecret
from pipebridge.findings import (
    PB_ASSUME_RUNNER,
    PB_ASSUME_RUNNER_LABEL,
    PB_ASSUME_WORKSPACE_ISOLATION,
    PB_CRED,
    PB_CRED_MAP,
    PB_CRED_SETUP,
    PB_MATRIX,
    PB_STASH_AMBIGUOUS,
    PB_STASH_MISSING,
    PB_WORKSPACE_CONTRACT_UNUSED,
    PB_WORKSPACE_TRANSFER,
)
from pipebridge.librarymap import load_library_map
from pipebridge.model import STATUS_UNSUPPORTED
from pipebridge.validation import run_actionlint
from pipebridge.workflow import generate_workflow
from pipebridge.workspace import (
    JobStashContract,
    WorkspaceContract,
    build_expected_contract_dict,
    load_workspace_contract,
)


REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_actionlint(
    workflow_text: str,
    tmp_path: Path,
    *,
    allow_if_false: bool = False,
) -> None:
    if shutil.which("actionlint") is None:
        pytest.skip("actionlint not installed")
    wf = tmp_path / "workflow.yml"
    wf.write_text(workflow_text, encoding="utf-8")
    result = run_actionlint(wf)
    if allow_if_false and not result["ok"]:
        errors = result.get("structural_errors") or []
        non_if_false = [
            e
            for e in errors
            if 'constant expression "false" in condition' not in e
        ]
        assert not non_if_false, f"actionlint failed beyond if: false: {result}"
        return
    assert result["ok"] is True, f"actionlint failed: {result}"


class TestMatrixJobGraphAndRunners:
    def test_prefix_fanout_fanin_suffix_and_consecutive_matrices(self) -> None:
        src = """pipeline {
    agent any
    stages {
        stage('Build') {
            steps { sh 'echo build' }
        }
        stage('Par') {
            parallel {
                stage('P1') { steps { sh 'echo p1' } }
                stage('P2') { steps { sh 'echo p2' } }
            }
        }
        stage('Matrix One') {
            matrix {
                axes { axis { name 'OS'; values 'ubuntu-latest', 'macos-latest' } }
                stages { stage('M1') { steps { sh 'echo m1' } } }
            }
        }
        stage('Matrix Two') {
            matrix {
                axes { axis { name 'PY'; values '3.10', '3.12' } }
                stages { stage('M2') { steps { sh 'echo m2' } } }
            }
        }
        stage('Deploy') {
            steps { sh 'echo deploy' }
        }
    }
}
"""
        analysis = analyze_source(src)
        jobs = analysis.job_graph.jobs
        assert [j.id for j in jobs] == ["build", "par-p1", "par-p2", "matrix-one", "matrix-two", "deploy"]
        assert [j.kind for j in jobs] == [
            "sequential",
            "parallel-branch",
            "parallel-branch",
            "matrix",
            "matrix",
            "sequential",
        ]
        assert jobs[0].needs == []
        assert jobs[1].needs == ["build"]
        assert jobs[2].needs == ["build"]
        assert jobs[3].needs == ["par-p1", "par-p2"]
        assert jobs[4].needs == ["matrix-one"]
        assert jobs[5].needs == ["matrix-two"]
        assert jobs[3].matrix is not None and len(jobs[3].matrix.cells) == 2
        assert [s.name for s in jobs[3].stages] == ["M1"]

    def test_runner_inheritance_and_axis_independence(self) -> None:
        src_inherit = """pipeline {
    agent { label 'linux-gpu' }
    stages {
        stage('M') {
            matrix {
                axes {
                    axis { name 'OS'; values 'ubuntu-latest', 'macos-latest' }
                    axis { name 'PLATFORM'; values 'windows-latest' }
                }
                stages { stage('Run') { steps { sh 'echo hi' } } }
            }
        }
    }
}
"""
        a1 = analyze_source(src_inherit)
        assert a1.job_graph.jobs[0].runs_on == ["self-hosted", "linux-gpu"]

        src_override_label = """pipeline {
    agent any
    stages {
        stage('M') {
            agent { label 'mac-arm' }
            matrix {
                axes { axis { name 'OS'; values 'ubuntu-latest' } }
                stages { stage('Run') { steps { sh 'echo hi' } } }
            }
        }
    }
}
"""
        a2 = analyze_source(src_override_label)
        assert a2.job_graph.jobs[0].runs_on == ["self-hosted", "mac-arm"]
        assert any(f.code == PB_ASSUME_RUNNER_LABEL for f in a2.findings)

        src_override_any = """pipeline {
    agent { label 'linux-gpu' }
    stages {
        stage('M') {
            agent any
            matrix {
                axes { axis { name 'OS'; values 'macos-latest' } }
                stages { stage('Run') { steps { sh 'echo hi' } } }
            }
        }
    }
}
"""
        a3 = analyze_source(src_override_any)
        assert a3.job_graph.jobs[0].runs_on == "ubuntu-latest"
        assert any(f.code == PB_ASSUME_RUNNER for f in a3.findings)


class TestMatrixEnvAndCredentialCollisions:
    @pytest.mark.parametrize("scope", ["pipeline", "enclosing", "inner"])
    def test_case_insensitive_env_collisions(self, scope: str) -> None:
        pipe_env = "environment { target = '1' }" if scope == "pipeline" else ""
        stage_env = "environment { target = '1' }" if scope == "enclosing" else ""
        inner_env = "environment { target = '1' }" if scope == "inner" else ""
        src = f"""pipeline {{
    agent any
    {pipe_env}
    stages {{
        stage('M') {{
            {stage_env}
            matrix {{
                axes {{ axis {{ name 'TARGET'; values 'linux' }} }}
                stages {{
                    stage('Run') {{
                        {inner_env}
                        steps {{ sh 'echo $TARGET' }}
                    }}
                }}
            }}
        }}
    }}
}}
"""
        analysis = analyze_source(src)
        assert any(
            f.code == PB_MATRIX and "collides with matrix axis 'TARGET'" in f.message
            for f in analysis.findings
        )
        assert analysis.job_graph.jobs[0].blocked is True

    def test_direct_credential_variable_collision_and_non_string_blocked(self) -> None:
        src_coll = """pipeline {
    agent any
    stages {
        stage('M') {
            matrix {
                axes { axis { name 'API_TOK'; values 'v1' } }
                stages {
                    stage('Run') {
                        steps {
                            withCredentials([string(credentialsId: 'id-1', variable: 'api_tok')]) {
                                sh 'echo ok'
                            }
                        }
                    }
                }
            }
        }
    }
}
"""
        analysis = analyze_source(
            src_coll,
            credential_map=CredentialMap(
                entries={"id-1": MappedSecret(secret="API_TOK_SECRET")}
            ),
            secrets_ready=True,
        )
        assert any(
            f.code == PB_MATRIX and "collides with matrix axis 'API_TOK'" in f.message
            for f in analysis.findings
        )
        assert len(analysis.credential_inventory.entries) == 1
        assert analysis.credential_inventory.entries[0].status == STATUS_UNSUPPORTED
        assert analysis.job_graph.jobs[0].stages[0].blocked is True

        src_non_string = """pipeline {
    agent any
    stages {
        stage('M') {
            matrix {
                axes { axis { name 'OS'; values 'linux' } }
                stages {
                    stage('Run') {
                        steps {
                            withCredentials([usernamePassword(credentialsId: 'up', usernameVariable: 'U', passwordVariable: 'P')]) {
                                sh 'echo ok'
                            }
                        }
                    }
                }
            }
        }
    }
}
"""
        a_non = analyze_source(src_non_string)
        assert any(f.code == PB_CRED for f in a_non.findings)
        assert len(a_non.credential_inventory.entries) == 1

    def test_helper_and_library_credential_variable_collisions(self, tmp_path: Path) -> None:
        lib_dir = tmp_path / "lib"
        (lib_dir / "vars").mkdir(parents=True)
        (lib_dir / "vars" / "withSecret.groovy").write_text(
            "def call() {\n"
            "  withCredentials([string(credentialsId: 'lib-id', variable: 'my_axis')]) {\n"
            "    sh 'echo lib'\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        src = """@Library('helpers@main') _
pipeline {
    agent any
    stages {
        stage('M') {
            matrix {
                axes { axis { name 'MY_AXIS'; values 'a' } }
                stages {
                    stage('LibStage') {
                        steps {
                            withSecret()
                        }
                    }
                }
            }
        }
    }
}
"""
        map_file = tmp_path / "library-map.json"
        map_file.write_text(
            json.dumps({"schema_version": 1, "libraries": {"helpers": {"path": "lib"}}}),
            encoding="utf-8",
        )
        lib_map = load_library_map(map_file)
        analysis = analyze_source(src, library_map=lib_map)
        assert any(
            f.code == PB_MATRIX and "collides with matrix axis 'MY_AXIS'" in f.message
            for f in analysis.findings
        )
        assert len(analysis.credential_inventory.entries) == 1
        assert analysis.credential_inventory.entries[0].call_chain
        assert len(analysis.library_inventory.calls) == 1

        # Jenkinsfile postlude helper function after pipeline block
        src_helper = """pipeline {
    agent any
    stages {
        stage('M') {
            matrix {
                axes { axis { name 'AXIS_VAR'; values 'a' } }
                stages {
                    stage('HelperStage') {
                        steps { helperCall() }
                    }
                }
            }
        }
    }
}
def helperCall() {
    withCredentials([string(credentialsId: 'h-id', variable: 'axis_var')]) {
        sh 'echo helper'
    }
}
"""
        a_helper = analyze_source(src_helper)
        assert any(
            f.code == PB_MATRIX and "collides with matrix axis 'AXIS_VAR'" in f.message
            for f in a_helper.findings
        )
        assert len(a_helper.credential_inventory.entries) == 1

    def test_credential_resolution_and_stage_clearing_isolated_by_exact_stage(self) -> None:
        src = """pipeline {
    agent any
    stages {
        stage('Run') {
            steps {
                sh 'echo top-level-ok'
            }
        }
        stage('M1') {
            matrix {
                axes { axis { name 'OS'; values 'linux' } }
                stages {
                    stage('Run') {
                        steps {
                            withCredentials([string(credentialsId: 'missing-id', variable: 'TOK')]) {
                                sh 'echo m1-secret'
                            }
                        }
                    }
                }
            }
        }
        stage('M2') {
            matrix {
                axes { axis { name 'OS'; values 'macos' } }
                stages {
                    stage('Run') {
                        steps {
                            withCredentials([string(credentialsId: 'ok-id', variable: 'TOK')]) {
                                sh 'echo m2-secret'
                            }
                        }
                    }
                }
            }
        }
    }
}
"""
        analysis = analyze_source(
            src,
            credential_map=CredentialMap(entries={"ok-id": MappedSecret(secret="OK_SECRET")}),
            secrets_ready=False,
        )
        assert any(f.code == PB_CRED_MAP for f in analysis.findings)
        assert any(f.code == PB_CRED_SETUP for f in analysis.findings)
        top_run, m1_job, m2_job = analysis.job_graph.jobs
        # Top-level 'Run' and M2's 'Run' must NOT be cleared when M1's 'Run' has missing map
        assert top_run.stages[0].blocked is False
        assert len(top_run.stages[0].steps) == 1
        assert m1_job.stages[0].blocked is True
        assert m1_job.stages[0].steps == []
        assert m2_job.stages[0].blocked is False
        assert len(m2_job.stages[0].steps) == 1
        assert len(analysis.credential_inventory.entries) == 2

        # Invalid secret name in credential map also blocks only the referencing inner stage
        bad_map_analysis = analyze_source(
            src,
            credential_map=CredentialMap(
                entries={
                    "missing-id": MappedSecret(secret="GITHUB_INVALID"),
                    "ok-id": MappedSecret(secret="OK_SECRET"),
                }
            ),
            secrets_ready=True,
        )
        assert any(f.code == PB_CRED_MAP for f in bad_map_analysis.findings)
        assert bad_map_analysis.job_graph.jobs[0].stages[0].blocked is False
        assert bad_map_analysis.job_graph.jobs[1].stages[0].blocked is True
        assert bad_map_analysis.job_graph.jobs[2].stages[0].blocked is False

    def test_single_line_repeated_inner_stage_names_clears_only_second_owner(self) -> None:
        # Both matrix parents and their inner 'Run' stages are on line 1.
        src = (
            "pipeline { agent any; stages { "
            "stage('M1') { matrix { axes { axis { name 'OS'; values 'linux' } } "
            "stages { stage('Run') { steps { sh 'echo m1' } } } } }; "
            "stage('M2') { matrix { axes { axis { name 'OS'; values 'macos' } } "
            "stages { stage('Run') { steps { withCredentials([string(credentialsId: 'missing-id', variable: 'TOK')]) { sh 'echo m2' } } } } } } "
            "} }"
        )
        analysis = analyze_source(src)
        assert any(f.code == PB_CRED_MAP for f in analysis.findings)
        m1_job, m2_job = analysis.job_graph.jobs
        assert m1_job.stages[0].blocked is False
        assert len(m1_job.stages[0].steps) == 1
        assert m2_job.stages[0].blocked is True
        assert m2_job.stages[0].steps == []

        # Helper-origin binding on the same single line inside M2's inner 'Run'
        src_helper = (
            "pipeline { agent any; stages { "
            "stage('M1') { matrix { axes { axis { name 'OS'; values 'linux' } } "
            "stages { stage('Run') { steps { sh 'echo m1' } } } } }; "
            "stage('M2') { matrix { axes { axis { name 'OS'; values 'macos' } } "
            "stages { stage('Run') { steps { useMissingCred() } } } } } "
            "} }\n"
            "def useMissingCred() { withCredentials([string(credentialsId: 'missing-id', variable: 'TOK')]) { sh 'echo h' } }\n"
        )
        a_helper = analyze_source(src_helper)
        assert any(f.code == PB_CRED_MAP for f in a_helper.findings)
        h_m1, h_m2 = a_helper.job_graph.jobs
        assert h_m1.stages[0].blocked is False
        assert len(h_m1.stages[0].steps) == 1
        assert h_m2.stages[0].blocked is True
        assert h_m2.stages[0].steps == []


class TestMatrixStashesAndWorkspaceContracts:
    def test_upstream_fanout_and_same_cell_local_stash_allowed(self) -> None:
        src = """pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'echo built > out.txt'
                stash name: 'dist', includes: 'out.txt'
            }
        }
        stage('M') {
            matrix {
                axes { axis { name 'OS'; values 'linux', 'macos' } }
                stages {
                    stage('Prep') {
                        steps {
                            unstash 'dist'
                            sh 'cp out.txt local.txt'
                            stash name: 'cell-local', includes: 'local.txt'
                        }
                    }
                    stage('Verify') {
                        steps {
                            unstash 'cell-local'
                            sh 'cat local.txt'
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
                "m": JobStashContract(produces_stashes=(), consumes_stashes=("dist",)),
            },
        )
        analysis = analyze_source(src, workspace_contract=contract)
        assert not [f for f in analysis.findings if f.code in (PB_STASH_AMBIGUOUS, PB_STASH_MISSING, PB_WORKSPACE_TRANSFER)]
        assert any(f.code == PB_ASSUME_WORKSPACE_ISOLATION for f in analysis.findings)
        build_job, m_job = analysis.job_graph.jobs
        assert build_job.cross_job_stashes_produced == ["dist"]
        assert m_job.cross_job_stashes_consumed == ["dist"]
        assert m_job.cross_job_stashes_produced == []
        assert m_job.stashes_produced == ["cell-local"]
        assert m_job.stashes_consumed == ["dist", "cell-local"]

    def test_local_stash_ordering_and_blocked_producer(self) -> None:
        bad_order = """pipeline {
    agent any
    stages {
        stage('M') {
            matrix {
                axes { axis { name 'OS'; values 'linux' } }
                stages {
                    stage('Early') { steps { unstash 'late-stash' } }
                    stage('Late') { steps { stash name: 'late-stash', includes: '*' } }
                }
            }
        }
    }
}
"""
        a_order = analyze_source(bad_order)
        assert any(f.code == PB_STASH_MISSING for f in a_order.findings)

        blocked_prod = """pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                withCredentials([usernamePassword(credentialsId: 'u', usernameVariable: 'U', passwordVariable: 'P')]) {
                    sh 'echo build'
                }
                stash name: 'dist', includes: '*'
            }
        }
        stage('M') {
            matrix {
                axes { axis { name 'OS'; values 'linux' } }
                stages { stage('Use') { steps { unstash 'dist' } } }
            }
        }
    }
}
"""
        a_prod = analyze_source(blocked_prod)
        assert any(f.code == PB_CRED for f in a_prod.findings)
        assert any(f.code == PB_STASH_MISSING for f in a_prod.findings)

    def test_matrix_produced_cross_job_stash_blocked_as_ambiguous(self) -> None:
        fixture = REPO_ROOT / "examples/parallel-matrix/negative/matrix-downstream-stash.Jenkinsfile"
        analysis = analyze_source(fixture.read_text(encoding="utf-8"))
        assert any(f.code == PB_STASH_AMBIGUOUS for f in analysis.findings)

    def test_workspace_contract_single_matrix_job_cases(self, tmp_path: Path) -> None:
        fixture = REPO_ROOT / "examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile"
        src = fixture.read_text(encoding="utf-8")

        # Missing contract -> PB-WORKSPACE-TRANSFER even for single matrix job
        a_missing = analyze_source(src)
        assert any(f.code == PB_WORKSPACE_TRANSFER for f in a_missing.findings)
        expected = build_expected_contract_dict(a_missing.job_graph)
        assert list(expected["jobs"].keys()) == ["cross-matrix"]

        # Unacknowledged -> PB-WORKSPACE-TRANSFER
        a_unack = analyze_source(
            src,
            workspace_contract=WorkspaceContract(
                schema_version=1,
                isolated_jobs_acknowledged=False,
                jobs={"cross-matrix": JobStashContract()},
            ),
        )
        assert any(f.code == PB_WORKSPACE_TRANSFER for f in a_unack.findings)

        # Mismatched / cell-ID key -> PB-WORKSPACE-TRANSFER + PB-WORKSPACE-CONTRACT-UNUSED
        a_mismatch = analyze_source(
            src,
            workspace_contract=WorkspaceContract(
                schema_version=1,
                isolated_jobs_acknowledged=True,
                jobs={"cell-1234567890ab": JobStashContract()},
            ),
        )
        codes_m = {f.code for f in a_mismatch.findings}
        assert PB_WORKSPACE_TRANSFER in codes_m
        assert PB_WORKSPACE_CONTRACT_UNUSED in codes_m

        # Satisfied contract -> no workspace blocker, still temporary PB-MATRIX gate (exit 2, all disabled, actionlint clean)
        ws_path = REPO_ROOT / "examples/parallel-matrix/success/matrix-two-axis.workspace-contract.json"
        contract = load_workspace_contract(ws_path)
        a_sat = analyze_source(src, workspace_contract=contract)
        assert not any(f.code == PB_WORKSPACE_TRANSFER for f in a_sat.findings)
        assert any(f.code == PB_ASSUME_WORKSPACE_ISOLATION for f in a_sat.findings)
        assert any(f.code == PB_MATRIX and "Matrix workflow lowering pending" in f.message for f in a_sat.findings)

        wf = generate_workflow(a_sat)
        assert "strategy:" not in wf
        assert "    if: false" in wf
        _run_actionlint(wf, tmp_path, allow_if_false=True)

        out_dir = tmp_path / "cli-out"
        rc = cli_main(
            [
                "convert",
                str(fixture),
                "--workspace-contract",
                str(ws_path),
                "--output",
                str(out_dir),
            ]
        )
        assert rc == 2
        assert "    if: false" in (out_dir / "workflow.yml").read_text(encoding="utf-8")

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
        assert "if: false" not in par_wf
        _run_actionlint(par_wf, tmp_path)
