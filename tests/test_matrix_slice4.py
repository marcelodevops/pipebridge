"""Tests for Increment 3 Slice 4: matrix reporting metadata."""

from __future__ import annotations

import json
from pathlib import Path

from pipebridge.analysis import analyze_source
from pipebridge.cli import main as cli_main
from pipebridge.reporting import build_report, render_markdown_report
from pipebridge.workflow import generate_workflow
from pipebridge.workspace import JobStashContract, WorkspaceContract, load_workspace_contract


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestMatrixReportingMetadata:
    def test_single_and_multi_axis_partial_overlapping_exclusions_and_cell_id_match(self) -> None:
        src = """pipeline {
    agent any
    stages {
        stage('Single') {
            matrix {
                axes { axis { name 'PY'; values '3.10', 'true', 'null' } }
                stages { stage('S1') { steps { sh 'echo 1' } } }
            }
        }
        stage('Multi') {
            failFast true
            matrix {
                axes {
                    axis { name 'null'; values 'a', 'b' }
                    axis { name 'OS'; values 'linux', 'macos', 'windows' }
                }
                excludes {
                    exclude { axis { name 'OS'; values 'windows' } }
                    exclude { axis { name 'null'; values 'b' }; axis { name 'OS'; values 'macos', 'linux' } }
                }
                stages { stage('S2') { steps { sh 'echo 2' } } }
            }
        }
    }
}
"""
        contract = WorkspaceContract(
            schema_version=1,
            isolated_jobs_acknowledged=True,
            jobs={"single": JobStashContract(), "multi": JobStashContract()},
        )
        analysis = analyze_source(src, workspace_contract=contract)
        assert analysis.conversion_ready is True
        report = build_report(analysis, "Jenkinsfile", validation=None)

        single_job_node, multi_job_node = analysis.job_graph.jobs
        single_rep, multi_rep = report["jobs"]

        assert single_rep["cell_count"] == 3
        assert single_rep["matrix_cells"] == [
            {"cell_id": c.cell_id, "coordinates": c.coordinates}
            for c in single_job_node.matrix.cells
        ]
        assert all(isinstance(v, str) for cell in single_rep["matrix_cells"] for v in cell["coordinates"].values())
        assert single_rep["matrix_summary"]["fail_fast"] is False

        # Multi: 6 raw - 2 (windows) - 2 (b & macos/linux) = 2 surviving: (a, linux), (a, macos)
        assert multi_rep["cell_count"] == 2
        assert multi_rep["matrix_cells"] == [
            {"cell_id": c.cell_id, "coordinates": c.coordinates}
            for c in multi_job_node.matrix.cells
        ]
        assert [c["coordinates"] for c in multi_rep["matrix_cells"]] == [
            {"null": "a", "OS": "linux"},
            {"null": "a", "OS": "macos"},
        ]
        assert all(isinstance(k, str) for c in multi_rep["matrix_cells"] for k in c["coordinates"])
        assert multi_rep["matrix_summary"]["fail_fast"] is True
        assert multi_rep["matrix_summary"]["raw_cell_count"] == 6

        md = render_markdown_report(report)
        assert "## Matrix strategy" in md
        assert "enabled (2 cell(s) from 6 raw)" in md
        assert "`true`" in md

    def test_valid_blocked_and_invalid_matrices_reported_honestly(self) -> None:
        # Valid expansion blocked elsewhere (missing --workspace-contract)
        valid_src = (
            REPO_ROOT / "examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile"
        ).read_text(encoding="utf-8")
        a_blocked = analyze_source(valid_src)
        assert a_blocked.conversion_blocked is True
        r_blocked = build_report(a_blocked, "Jenkinsfile", validation=None)
        job_blocked = r_blocked["jobs"][0]
        assert job_blocked["blocked"] is True
        assert job_blocked["cell_count"] == 3
        assert len(job_blocked["matrix_cells"]) == 3
        md_blocked = render_markdown_report(r_blocked)
        assert "valid expansion (3 cell(s) from 4 raw), execution blocked by findings" in md_blocked

        # Invalid matrix (0 surviving cells -> PB-MATRIX-LIMIT)
        invalid_src = (
            REPO_ROOT / "examples/parallel-matrix/negative/matrix-empty-excludes.Jenkinsfile"
        ).read_text(encoding="utf-8")
        a_invalid = analyze_source(invalid_src)
        assert a_invalid.conversion_blocked is True
        r_invalid = build_report(a_invalid, "Jenkinsfile", validation=None)
        job_invalid = r_invalid["jobs"][0]
        assert job_invalid["blocked"] is True
        assert job_invalid["cell_count"] is None
        assert job_invalid["matrix_cells"] == []
        assert job_invalid["matrix_summary"] is None
        md_invalid = render_markdown_report(r_invalid)
        assert "expansion unavailable" in md_invalid

    def test_markdown_escaping_with_punctuation_backticks_and_pipes(self) -> None:
        src = r"""pipeline {
    agent any
    stages {
        stage('M|pipe`tick') {
            matrix {
                axes {
                    axis { name 'VAL'; values 'a|b', 'c`d`', '``lead', 'e\\f' }
                }
                stages { stage('Run') { steps { sh 'echo ok' } } }
            }
        }
    }
}
"""
        contract = WorkspaceContract(
            schema_version=1,
            isolated_jobs_acknowledged=True,
            jobs={"m-pipe-tick": JobStashContract()},
        )
        analysis = analyze_source(src, workspace_contract=contract)
        report = build_report(analysis, "Jenkinsfile", validation=None)
        md = render_markdown_report(report)
        # Code spans use a backtick fence longer than any embedded run, with space padding
        # when the content starts or ends with a backtick, and literal backslashes preserved.
        assert "``a\\|b``" not in md
        assert "`a\\|b`" in md
        assert "`` c`d` ``" in md
        assert "``` ``lead ```" in md
        assert "`e\\f`" in md
        assert "`e\\\\f`" not in md
        # Table rows inside Matrix strategy must stay well-formed
        cell_rows = [ln for ln in md.splitlines() if ln.startswith("| `cell-")]
        assert len(cell_rows) == 4

    def test_api_and_cli_report_consistency_and_unchanged_workflow(self, tmp_path: Path) -> None:
        fixture = REPO_ROOT / "examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile"
        ws_path = REPO_ROOT / "examples/parallel-matrix/success/matrix-two-axis.workspace-contract.json"
        out_dir = tmp_path / "out"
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
        assert rc == 0
        cli_json = json.loads((out_dir / "migration-report.json").read_text(encoding="utf-8"))
        cli_md = (out_dir / "migration-report.md").read_text(encoding="utf-8")
        cli_wf = (out_dir / "workflow.yml").read_text(encoding="utf-8")

        analysis = analyze_source(
            fixture.read_text(encoding="utf-8"),
            workspace_contract=load_workspace_contract(ws_path),
        )
        api_wf = generate_workflow(analysis, source_name=fixture.name)
        assert cli_wf == api_wf
        api_report = build_report(
            analysis,
            str(fixture),
            validation=None,
        )
        assert cli_json["jobs"] == api_report["jobs"]
        assert "## Matrix strategy" in cli_md

    def test_non_matrix_reports_and_workflows_unchanged(self, tmp_path: Path) -> None:
        seq_src = (REPO_ROOT / "examples/python-build/Jenkinsfile").read_text(encoding="utf-8")
        seq_analysis = analyze_source(seq_src)
        seq_wf = generate_workflow(seq_analysis)
        assert seq_wf == (
            REPO_ROOT / "examples/python-build/migration/workflow.yml"
        ).read_text(encoding="utf-8")
        seq_report = build_report(seq_analysis, "Jenkinsfile", validation=None)
        assert "cell_count" not in seq_report["jobs"][0]
        assert "matrix_cells" not in seq_report["jobs"][0]
        assert "## Matrix strategy" not in render_markdown_report(seq_report)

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
        par_report = build_report(par_analysis, "Jenkinsfile", validation=None)
        assert all("cell_count" not in j and "matrix_cells" not in j for j in par_report["jobs"])
        assert "## Matrix strategy" not in render_markdown_report(par_report)
