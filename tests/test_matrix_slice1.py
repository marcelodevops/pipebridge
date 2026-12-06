"""Tests for Increment 3 Slice 1: declarative matrix models, parser, and cell IDs."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from pipebridge.analysis import analyze_source
from pipebridge.cli import main as cli_main
from pipebridge.credentialdiscovery import DiscoveryInventoryResult
from pipebridge.credentialreport import build_credential_discovery_artifacts
from pipebridge.findings import (
    PB_AGENT,
    PB_INTERP,
    PB_MATRIX,
    PB_MATRIX_LIMIT,
    PB_PARALLEL,
    PB_PARALLEL_FAILFAST,
    PB_POST,
    PB_SYNTAX,
    PB_TOOLS,
    PB_WHEN,
)
from pipebridge.librarymap import LibraryEntry, LibraryMap
from pipebridge.model import assign_cell_ids
from pipebridge.parser import parse
from pipebridge.workflow import generate_workflow


REPO_ROOT = Path(__file__).resolve().parent.parent


def _matrix_jenkinsfile(
    axes_block: str,
    *,
    excludes_block: str = "",
    fail_fast_line: str = "",
    inner_stages: str = """
                    stage('Run') {
                        steps {
                            sh 'echo "run"'
                        }
                    }""",
) -> str:
    return f"""pipeline {{
    agent any
    stages {{
        stage('MatrixStage') {{
            {fail_fast_line}
            matrix {{
                axes {{
{axes_block}
                }}
{excludes_block}
                stages {{
{inner_stages}
                }}
            }}
        }}
    }}
}}
"""


class TestMatrixLiteralParsingAndExclusions:
    def test_literal_axes_quoted_scalars_and_coordinate_order(self) -> None:
        src = _matrix_jenkinsfile(
            """
                    axis {
                        name 'PY'
                        values '3.10', 'true', 'false', 'null', '18'
                    }
                    axis {
                        name 'OS'
                        values 'ubuntu-latest', 'macos-latest'
                    }""",
            fail_fast_line="failFast true",
        )
        res = parse(src)
        assert not [f for f in res.findings if f.is_blocker]
        assert res.pipeline is not None
        assert res.pipeline.has_matrix is True
        stage = res.pipeline.stages[0]
        assert stage.is_matrix is True
        assert stage.fail_fast is True
        spec = stage.matrix
        assert spec is not None
        assert spec.fail_fast is True
        assert spec.raw_cell_count == 10
        assert [a.name for a in spec.axes] == ["PY", "OS"]
        assert spec.axes[0].values == ("3.10", "true", "false", "null", "18")
        assert all(isinstance(v, str) for cell in spec.cells for v in cell.coordinates.values())
        expected_coords = [
            {"PY": py, "OS": os_name}
            for py in ("3.10", "true", "false", "null", "18")
            for os_name in ("ubuntu-latest", "macos-latest")
        ]
        assert [c.coordinates for c in spec.cells] == expected_coords
        assert spec.span is not None and spec.span.line > 0
        assert spec.axes[0].span.line > 0

    def test_partial_overlapping_and_multivalue_exclusions(self) -> None:
        src = _matrix_jenkinsfile(
            """
                    axis {
                        name 'OS'
                        values 'linux', 'macos', 'windows'
                    }
                    axis {
                        name 'PY'
                        values '3.10', '3.11', '3.12'
                    }
                    axis {
                        name 'MODE'
                        values 'fast', 'full'
                    }""",
            excludes_block="""
                excludes {
                    exclude {
                        axis {
                            name 'OS'
                            values 'windows'
                        }
                    }
                    exclude {
                        axis {
                            name 'OS'
                            values 'macos', 'linux'
                        }
                        axis {
                            name 'PY'
                            values '3.10'
                        }
                    }
                    exclude {
                        axis {
                            name 'OS'
                            values 'macos'
                        }
                        axis {
                            name 'MODE'
                            values 'full'
                        }
                    }
                }""",
        )
        res = parse(src)
        assert not [f for f in res.findings if f.is_blocker]
        spec = res.pipeline.stages[0].matrix
        assert spec is not None
        assert spec.raw_cell_count == 18
        # Excluded:
        # - all windows (6)
        # - (macos|linux) & 3.10 (4)
        # - macos & full (remaining 3.11/3.12 -> 2; 3.10 overlaps)
        # Surviving = 18 - 6 - 4 - 2 = 6
        assert [c.coordinates for c in spec.cells] == [
            {"OS": "linux", "PY": "3.11", "MODE": "fast"},
            {"OS": "linux", "PY": "3.11", "MODE": "full"},
            {"OS": "linux", "PY": "3.12", "MODE": "fast"},
            {"OS": "linux", "PY": "3.12", "MODE": "full"},
            {"OS": "macos", "PY": "3.11", "MODE": "fast"},
            {"OS": "macos", "PY": "3.12", "MODE": "fast"},
        ]

    def test_failfast_false_allowed_without_parallel_blocker(self) -> None:
        src = _matrix_jenkinsfile(
            "axis { name 'A'; values '1', '2' }",
            fail_fast_line="failFast false",
        )
        res = parse(src)
        assert not [f for f in res.findings if f.code == PB_PARALLEL_FAILFAST]
        assert res.pipeline.stages[0].matrix is not None
        assert res.pipeline.stages[0].matrix.fail_fast is False

    @pytest.mark.parametrize(
        ("fail_fast_before", "fail_fast_after", "expected"),
        [
            ("", "", False),
            ("failFast false", "", False),
            ("failFast true", "", True),
            ("", "failFast false", False),
            ("", "failFast true", True),
        ],
    )
    def test_failfast_omitted_false_true_before_and_after_matrix(
        self,
        fail_fast_before: str,
        fail_fast_after: str,
        expected: bool,
    ) -> None:
        src = f"""pipeline {{
    agent any
    stages {{
        stage('MatrixStage') {{
            {fail_fast_before}
            matrix {{
                axes {{ axis {{ name 'A'; values '1', '2' }} }}
                stages {{
                    stage('Run') {{
                        steps {{ sh 'echo "run"' }}
                    }}
                }}
            }}
            {fail_fast_after}
        }}
    }}
}}
"""
        res = parse(src)
        assert not [f for f in res.findings if f.is_blocker]
        stage = res.pipeline.stages[0]
        assert stage.matrix is not None
        assert stage.matrix.fail_fast is expected


class TestMatrixExpansionBoundaries:
    def test_raw_4096_pruned_to_256_surviving_succeeds(self) -> None:
        # 64 x 64 = 4096 raw; exclude 60 values of A1 -> 4 x 64 = 256 surviving
        a1_vals = ", ".join(f"'a{i}'" for i in range(64))
        a2_vals = ", ".join(f"'b{i}'" for i in range(64))
        excl_vals = ", ".join(f"'a{i}'" for i in range(60))
        src = _matrix_jenkinsfile(
            f"""
                    axis {{ name 'A1'; values {a1_vals} }}
                    axis {{ name 'A2'; values {a2_vals} }}""",
            excludes_block=f"""
                excludes {{
                    exclude {{
                        axis {{ name 'A1'; values {excl_vals} }}
                    }}
                }}""",
        )
        res = parse(src)
        assert not [f for f in res.findings if f.is_blocker]
        spec = res.pipeline.stages[0].matrix
        assert spec is not None
        assert spec.raw_cell_count == 4096
        assert len(spec.cells) == 256

    def test_raw_4097_rejected_before_materializing_tuples(self) -> None:
        # 17 x 241 = 4097 raw combinations
        a1_vals = ", ".join(f"'a{i}'" for i in range(17))
        a2_vals = ", ".join(f"'b{i}'" for i in range(241))
        src = _matrix_jenkinsfile(
            f"""
                    axis {{ name 'A1'; values {a1_vals} }}
                    axis {{ name 'A2'; values {a2_vals} }}""",
        )
        with patch(
            "pipebridge.parser._Parser._compute_surviving_matrix_cells",
            side_effect=AssertionError("must not materialize >4096 combinations"),
        ):
            res = parse(src)
        codes = {f.code for f in res.findings}
        assert PB_MATRIX_LIMIT in codes
        assert res.pipeline.stages[0].blocked is True
        assert res.pipeline.stages[0].matrix is None

    def test_surviving_256_accepted_and_257_rejected(self) -> None:
        # 256 = 16 x 16 -> accepted
        vals_16 = ", ".join(f"'v{i}'" for i in range(16))
        src_ok = _matrix_jenkinsfile(
            f"""
                    axis {{ name 'X'; values {vals_16} }}
                    axis {{ name 'Y'; values {vals_16} }}""",
        )
        res_ok = parse(src_ok)
        assert not [f for f in res_ok.findings if f.is_blocker]
        assert len(res_ok.pipeline.stages[0].matrix.cells) == 256

        # 257 = 257 x 1 -> rejected with PB-MATRIX-LIMIT
        vals_257 = ", ".join(f"'v{i}'" for i in range(257))
        src_bad = _matrix_jenkinsfile(f"axis {{ name 'X'; values {vals_257} }}")
        res_bad = parse(src_bad)
        assert PB_MATRIX_LIMIT in {f.code for f in res_bad.findings}
        assert res_bad.pipeline.stages[0].matrix is None

    def test_zero_surviving_cells_rejected(self) -> None:
        src = (
            REPO_ROOT / "examples/parallel-matrix/negative/matrix-empty-excludes.Jenkinsfile"
        ).read_text(encoding="utf-8")
        res = parse(src)
        assert PB_MATRIX_LIMIT in {f.code for f in res.findings}
        assert res.pipeline.stages[0].blocked is True


class TestMatrixValidationAndUnsupportedConstructs:
    @pytest.mark.parametrize(
        "axis_name",
        [
            "1BAD",
            "BAD-NAME",
            "GITHUB_TOKEN",
            "RUNNER_OS",
            "PIPEBRIDGE_STASH_ROOT",
            "include",
            "exclude",
            "matrix",
            "strategy",
            "env",
            "job",
            "steps",
            "runner",
            "needs",
            "inputs",
            "secrets",
            "github",
        ],
    )
    def test_invalid_and_reserved_axis_names_rejected(self, axis_name: str) -> None:
        src = _matrix_jenkinsfile(f"axis {{ name '{axis_name}'; values 'a' }}")
        res = parse(src)
        assert PB_MATRIX in {f.code for f in res.findings}
        assert res.pipeline.stages[0].blocked is True

    def test_case_insensitive_duplicate_axis_rejected(self) -> None:
        src = _matrix_jenkinsfile(
            """
                    axis { name 'OS'; values 'linux' }
                    axis { name 'os'; values 'macos' }"""
        )
        res = parse(src)
        assert PB_MATRIX in {f.code for f in res.findings}

    def test_duplicate_or_empty_axis_values_rejected(self) -> None:
        dup_src = _matrix_jenkinsfile("axis { name 'A'; values 'x', 'x' }")
        assert PB_MATRIX in {f.code for f in parse(dup_src).findings}

        empty_src = _matrix_jenkinsfile("axis { name 'A'; values '' }")
        assert PB_MATRIX in {f.code for f in parse(empty_src).findings}

    def test_dynamic_interpolated_axis_rejected(self) -> None:
        src = (
            REPO_ROOT / "examples/parallel-matrix/negative/matrix-dynamic-groovy.Jenkinsfile"
        ).read_text(encoding="utf-8")
        codes = {f.code for f in parse(src).findings}
        assert PB_INTERP in codes
        assert PB_MATRIX in codes

    def test_notvalues_and_malformed_exclusions_rejected(self) -> None:
        not_vals = _matrix_jenkinsfile("axis { name 'A'; notValues 'x' }")
        assert PB_MATRIX in {f.code for f in parse(not_vals).findings}

        unknown_axis = _matrix_jenkinsfile(
            "axis { name 'A'; values '1' }",
            excludes_block="excludes { exclude { axis { name 'MISSING'; values '1' } } }",
        )
        assert PB_MATRIX in {f.code for f in parse(unknown_axis).findings}

        undeclared_val = _matrix_jenkinsfile(
            "axis { name 'A'; values '1' }",
            excludes_block="excludes { exclude { axis { name 'A'; values '2' } } }",
        )
        assert PB_MATRIX in {f.code for f in parse(undeclared_val).findings}

        dup_in_exc = _matrix_jenkinsfile(
            "axis { name 'A'; values '1', '2' }",
            excludes_block=(
                "excludes { exclude { axis { name 'A'; values '1' } "
                "axis { name 'A'; values '2' } } }"
            ),
        )
        assert PB_MATRIX in {f.code for f in parse(dup_in_exc).findings}

    def test_forbidden_matrix_subsections_and_inner_nested_constructs(self) -> None:
        for section, expected_code in [
            ("agent any", PB_AGENT),
            ("when { branch 'main' }", PB_WHEN),
            ("tools { jdk '17' }", PB_TOOLS),
            ("post { always { echo 'hi' } }", PB_POST),
        ]:
            src = f"""pipeline {{
    agent any
    stages {{
        stage('M') {{
            matrix {{
                {section}
                axes {{ axis {{ name 'A'; values '1' }} }}
                stages {{ stage('S') {{ steps {{ sh 'echo 1' }} }} }}
            }}
        }}
    }}
}}"""
            assert expected_code in {f.code for f in parse(src).findings}

        inner_agent = _matrix_jenkinsfile(
            "axis { name 'A'; values '1' }",
            inner_stages="stage('S') { agent any\n steps { sh 'echo 1' } }",
        )
        assert PB_AGENT in {f.code for f in parse(inner_agent).findings}

        inner_parallel = _matrix_jenkinsfile(
            "axis { name 'A'; values '1' }",
            inner_stages=(
                "stage('S') { parallel { stage('B') { steps { sh 'echo 1' } } } }"
            ),
        )
        assert PB_PARALLEL in {f.code for f in parse(inner_parallel).findings}

        inner_stages_nested = _matrix_jenkinsfile(
            "axis { name 'A'; values '1' }",
            inner_stages="stage('S') { stages { stage('N') { steps { sh 'echo 1' } } } }",
        )
        assert PB_SYNTAX in {f.code for f in parse(inner_stages_nested).findings}


class TestAssignCellIds:
    def test_deterministic_and_prefix_extension_and_full_digest_fallback(self) -> None:
        coords = [{"OS": "ubuntu", "PY": "3.10"}, {"OS": "macos", "PY": "3.11"}]
        first = assign_cell_ids(coords)
        second = assign_cell_ids(coords)
        assert first == second
        assert len(first[0].cell_id) == len("cell-") + 12

        # Prefix collision at 12 chars, unique at 16 chars
        def prefix12_collide(data: bytes) -> str:
            s = data.decode("utf-8")
            suffix = "1111" if "ubuntu" in s else "2222"
            return ("a" * 12) + suffix + ("0" * 48)

        extended = assign_cell_ids(coords, digest=prefix12_collide)
        assert extended[0].cell_id == f"cell-{'a' * 12}1111"
        assert extended[1].cell_id == f"cell-{'a' * 12}2222"

        # Forced full 64-char collision -> ordinal fallback -2, -3
        three = [{"A": "1"}, {"A": "2"}, {"A": "3"}]
        forced = assign_cell_ids(three, digest=lambda _b: "f" * 64)
        assert [c.cell_id for c in forced] == [
            f"cell-{'f' * 64}",
            f"cell-{'f' * 64}-2",
            f"cell-{'f' * 64}-3",
        ]


class TestSlice1BlockingProvenanceAndByteIdentity:
    def test_valid_matrix_stays_blocked_at_api_and_cli_levels(self, tmp_path: Path) -> None:
        fixture = REPO_ROOT / "examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile"
        src = fixture.read_text(encoding="utf-8")
        analysis = analyze_source(src)
        assert analysis.conversion_blocked is True
        matrix_findings = [f for f in analysis.findings if f.code == PB_MATRIX]
        assert matrix_findings
        assert "Matrix workflow lowering pending" in matrix_findings[0].message

        workflow = generate_workflow(analysis)
        assert "    if: false" in workflow

        out_dir = tmp_path / "out"
        rc = cli_main(["convert", str(fixture), "--output", str(out_dir)])
        assert rc == 2
        assert "    if: false" in (out_dir / "workflow.yml").read_text(encoding="utf-8")

    def test_inner_stage_credentials_and_library_provenance_preserved(self, tmp_path: Path) -> None:
        lib_dir = tmp_path / "lib"
        (lib_dir / "vars").mkdir(parents=True)
        (lib_dir / "vars" / "myHelper.groovy").write_text(
            "def call(String msg) { sh \"echo ${msg}\" }\n",
            encoding="utf-8",
        )
        src = f"""@Library('helpers@main') _
pipeline {{
    agent any
    stages {{
        stage('M') {{
            matrix {{
                axes {{ axis {{ name 'OS'; values 'linux' }} }}
                stages {{
                    stage('InnerCreds') {{
                        steps {{
                            withCredentials([string(credentialsId: 'api-tok', variable: 'API_TOK')]) {{
                                sh 'echo ok'
                            }}
                            myHelper('hi')
                        }}
                    }}
                }}
            }}
        }}
    }}
}}
"""
        lib_map = LibraryMap(
            entries={"helpers": LibraryEntry(name="helpers", path=lib_dir, root=tmp_path)}
        )
        analysis = analyze_source(src, library_map=lib_map, source_path="Jenkinsfile")
        assert len(analysis.credential_inventory.entries) == 1
        entry = analysis.credential_inventory.entries[0]
        assert entry.credential_id == "api-tok"
        assert entry.stage_name == "InnerCreds"
        assert entry.span.line == 11
        assert len(analysis.library_inventory.calls) == 1
        assert analysis.library_inventory.calls[0].name == "myHelper"

        artifacts = build_credential_discovery_artifacts(
            DiscoveryInventoryResult(
                jenkins_url="https://jenkins.example",
                jenkins_job=None,
                folder_context_searched=False,
                lookup_coverage="complete",
                contexts_queried=(),
                records=(),
            ),
            source_findings=analysis.findings,
        )
        assert artifacts.report_json["source_inventory_coverage"] == "incomplete"

    def test_unaffected_sequential_and_parallel_workflows_remain_byte_identical(
        self, tmp_path: Path
    ) -> None:
        from pipebridge.workspace import load_workspace_contract

        seq_src = (REPO_ROOT / "examples/python-build/Jenkinsfile").read_text(encoding="utf-8")
        seq_expected = (
            REPO_ROOT / "examples/python-build/migration/workflow.yml"
        ).read_text(encoding="utf-8")
        seq_analysis = analyze_source(seq_src)
        assert generate_workflow(seq_analysis) == seq_expected

        par_jf = REPO_ROOT / "examples/parallel-matrix/success/build-parallel-package.Jenkinsfile"
        par_ws = (
            REPO_ROOT
            / "examples/parallel-matrix/success/build-parallel-package.workspace-contract.json"
        )
        par_analysis = analyze_source(
            par_jf.read_text(encoding="utf-8"),
            workspace_contract=load_workspace_contract(par_ws),
        )
        assert par_analysis.conversion_ready is True
        par_wf = generate_workflow(par_analysis, output_dir=tmp_path)
        assert "strategy:" not in par_wf
        assert "strategy.job-index" not in par_wf
        assert "if: false" not in par_wf
