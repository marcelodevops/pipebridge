"""Tests for Slice 1 of docs/when-translation-design.md: bounded when parser & AST."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.credentials import load_credential_map
from pipebridge.credentialdiscovery import DiscoveryInventoryResult
from pipebridge.credentialreport import build_credential_discovery_artifacts
from pipebridge.errors import LexError
from pipebridge.findings import PB_INTERP, PB_WHEN
from pipebridge.librarymap import load_library_map
from pipebridge.model import Span, WhenAllOf, WhenAnyOf, WhenEnv, WhenNot
from pipebridge.parser import parse
from pipebridge.workflow import generate_workflow

REPO_ROOT = Path(__file__).resolve().parent.parent


def _parse(src: str):
    return parse(src)


# ---------------------------------------------------------------------------
# 1. Accepted grammar, field ordering, parentheses, comments, statement sep
# ---------------------------------------------------------------------------


def test_when_env_field_orders_parentheses_and_comments():
    src = """pipeline {
    agent any
    stages {
        stage('Build') {
            when {
                // leading comment
                environment name: 'ENV_A', value: 'one'
                environment value: 'two', name: "ENV_B" /* inline */
                environment(name: 'ENV_C', value: 'three')
                environment(
                    value: 'four',
                    name: 'ENV_D'
                ); environment name: 'ENV_E', value: ''
            }
            steps {
                sh 'echo ok'
            }
        }
    }
}
"""
    res = _parse(src)
    st = res.pipeline.stages[0]
    assert isinstance(st.when, WhenAllOf)
    assert len(st.when.conditions) == 5
    envs = st.when.conditions
    assert [(e.name, e.value) for e in envs] == [
        ("ENV_A", "one"),
        ("ENV_B", "two"),
        ("ENV_C", "three"),
        ("ENV_D", "four"),
        ("ENV_E", ""),
    ]
    assert envs[0].span == Span(line=7, col=17)
    assert envs[1].span == Span(line=8, col=17)
    # Temporary Slice 1 gate keeps stage blocked and exits 2
    assert st.blocked is True
    assert [f.code for f in res.findings if f.severity == "blocker"] == [PB_WHEN]


def test_when_boolean_combinators_allof_anyof_not():
    src = """pipeline {
    agent any
    stages {
        stage('Deploy') {
            when {
                allOf {
                    environment name: 'DEPLOY_ENV', value: 'production'
                    not {
                        environment name: 'FLAG_FALSE', value: 'false'
                    }
                    anyOf {
                        environment name: 'FLAG_ZERO', value: '0'
                        environment name: 'STR_NULL', value: 'null'
                    }
                }
            }
            steps {
                sh 'echo deploy'
            }
        }
    }
}
"""
    res = _parse(src)
    w = res.pipeline.stages[0].when
    assert isinstance(w, WhenAllOf)
    assert len(w.conditions) == 3
    assert isinstance(w.conditions[0], WhenEnv)
    assert isinstance(w.conditions[1], WhenNot)
    assert isinstance(w.conditions[1].condition, WhenEnv)
    assert w.conditions[1].condition.value == "false"
    assert isinstance(w.conditions[2], WhenAnyOf)
    assert [c.value for c in w.conditions[2].conditions] == ["0", "null"]


# ---------------------------------------------------------------------------
# 2. Arity, duplicates, depth boundaries (20 vs 21), unsupported forms
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "when_body",
    [
        "",
        "allOf {}",
        "anyOf {}",
        "not {}",
        "not {\n environment name: 'A', value: '1'\n environment name: 'B', value: '2'\n}",
    ],
)
def test_when_invalid_arity_blocked_with_pb_when(when_body: str):
    src = f"""pipeline {{
    agent any
    stages {{
        stage('S') {{
            when {{
                {when_body}
            }}
            steps {{ sh 'echo hi' }}
        }}
    }}
}}
"""
    res = _parse(src)
    st = res.pipeline.stages[0]
    assert st.when is None
    assert st.blocked is True
    assert any(f.code == PB_WHEN for f in res.findings)


def test_duplicate_when_section_blocked():
    src = """pipeline {
    agent any
    stages {
        stage('S') {
            when { environment name: 'A', value: '1' }
            when { environment name: 'B', value: '2' }
            steps { sh 'echo hi' }
        }
    }
}
"""
    res = _parse(src)
    st = res.pipeline.stages[0]
    assert st.blocked is True
    assert any(f.code == PB_WHEN and "Duplicate 'when'" in f.message for f in res.findings)


def _nested_not_when(depth: int) -> str:
    # depth 1 = WhenEnv; depth N = (N-1) nested `not { ... }` around `environment`.
    inner = "environment name: 'K', value: 'V'"
    for _ in range(depth - 1):
        inner = f"not {{ {inner} }}"
    return f"""pipeline {{
    agent any
    stages {{
        stage('Depth') {{
            when {{ {inner} }}
            steps {{ sh 'echo ok' }}
        }}
    }}
}}
"""


def test_when_depth_20_accepted_and_depth_21_rejected():
    res20 = _parse(_nested_not_when(20))
    st20 = res20.pipeline.stages[0]
    assert st20.when is not None
    assert isinstance(st20.when, WhenNot)
    assert [f.code for f in res20.findings if f.severity == "blocker"] == [PB_WHEN]
    assert "gated until Slice 3" in res20.findings[0].message

    res21 = _parse(_nested_not_when(21))
    st21 = res21.pipeline.stages[0]
    assert st21.when is None
    assert st21.blocked is True
    assert any(f.code == PB_WHEN and "maximum depth of 20" in f.message for f in res21.findings)


@pytest.mark.parametrize(
    "cond",
    [
        "branch 'main'",
        "tag 'v*'",
        "changeRequest()",
        "expression { return env.FOO == 'bar' }",
        "beforeAgent true",
        "beforeInput true",
        "beforeOptions true",
    ],
)
def test_unsupported_when_conditions_and_directives_blocked(cond: str):
    src = f"""pipeline {{
    agent any
    stages {{
        stage('U') {{
            when {{
                {cond}
            }}
            steps {{ sh 'echo u' }}
        }}
    }}
}}
"""
    res = _parse(src)
    st = res.pipeline.stages[0]
    assert st.when is None
    assert st.blocked is True
    assert any(f.code == PB_WHEN for f in res.findings)


def test_enclosing_parallel_and_matrix_when_blocked():
    src = """pipeline {
    agent any
    stages {
        stage('Enclosing Parallel') {
            when { environment name: 'A', value: '1' }
            parallel {
                stage('B1') { steps { sh 'echo 1' } }
            }
        }
        stage('Enclosing Matrix') {
            when { environment name: 'A', value: '1' }
            matrix {
                axes { axis { name 'X'; values '1' } }
                stages { stage('M1') { steps { sh 'echo m' } } }
            }
        }
    }
}
"""
    res = _parse(src)
    for st in res.pipeline.stages:
        assert st.when is None
        assert st.blocked is True
    when_findings = [f for f in res.findings if f.code == PB_WHEN]
    assert len(when_findings) == 2
    assert "enclosing parallel" in when_findings[0].message
    assert "enclosing matrix" in when_findings[1].message


# ---------------------------------------------------------------------------
# 3. String decoding, interpolation, malformed inputs, and lexer exit-1
# ---------------------------------------------------------------------------


def test_when_string_decoding_unicode_quotes_backslashes():
    src = r"""pipeline {
    agent any
    stages {
        stage('Strings') {
            when {
                environment name: 'UNI', value: 'café-✓'
                environment name: 'BS', value: 'a\\b\'c'
                environment name: 'DQ', value: "x\"y"
            }
            steps { sh 'echo ok' }
        }
    }
}
"""
    res = _parse(src)
    w = res.pipeline.stages[0].when
    assert isinstance(w, WhenAllOf)
    assert [(c.name, c.value) for c in w.conditions] == [
        ("UNI", "café-✓"),
        ("BS", "a\\b'c"),
        ("DQ", 'x"y'),
    ]


@pytest.mark.parametrize(
    "bad_env,expected_code",
    [
        ("environment name: '''A''', value: 'B'", PB_WHEN),
        ('environment name: "A", value: """B"""', PB_WHEN),
        ('environment name: "A", value: "${BUILD_NUMBER}"', PB_INTERP),
        ('environment name: "$VAR", value: "1"', PB_INTERP),
        ("environment name: DYNAMIC_VAR, value: '1'", PB_WHEN),
        ("environment name: '', value: '1'", PB_WHEN),
        ("environment name: 'A'", PB_WHEN),
        ("environment name: 'A', name: 'B', value: '1'", PB_WHEN),
        ("environment name: 'A', value: '1', extra: '2'", PB_WHEN),
        ("environment(name: 'A', value: '1'", PB_WHEN),
        ("environment name: 'A', value: '1')", PB_WHEN),
    ],
)
def test_when_env_invalid_forms_blocked_with_exact_code(bad_env: str, expected_code: str):
    src = f"""pipeline {{
    agent any
    stages {{
        stage('Bad') {{
            when {{
                {bad_env}
            }}
            steps {{ sh 'echo bad' }}
        }}
    }}
}}
"""
    res = _parse(src)
    st = res.pipeline.stages[0]
    assert st.when is None
    assert st.blocked is True
    assert any(f.code == expected_code for f in res.findings)


def test_genuinely_malformed_lexer_error_preserves_exit_1(tmp_path: Path):
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        "pipeline {\n  agent any\n  stages {\n    stage('Broken') {\n"
        "      when { environment name: 'A', value: 'unterminated }\n"
        "      steps { sh 'echo hi' }\n    }\n  }\n}\n",
        encoding="utf-8",
    )
    with pytest.raises(LexError):
        analyze_source(jf.read_text(encoding="utf-8"), source_path=str(jf))
    assert main(["convert", str(jf), "--output", str(tmp_path / "out")]) == 1


# ---------------------------------------------------------------------------
# 4. Ownership across sequential, parallel, matrix, repeated & same-line
# ---------------------------------------------------------------------------


def test_when_ownership_sequential_parallel_matrix_repeated_and_same_line():
    src = """pipeline {
    agent any
    stages {
        stage('Dup') { when { environment name: 'S', value: '1' } steps { sh 'echo s1' } } stage('Dup') { when { environment name: 'S', value: '2' } steps { sh 'echo s2' } }
        stage('Fanout') {
            parallel {
                stage('Branch') { when { environment name: 'P', value: 'a' } steps { sh 'echo pa' } }
                stage('Branch') { when { environment name: 'P', value: 'b' } steps { sh 'echo pb' } }
            }
        }
        stage('Mat') {
            matrix {
                axes { axis { name 'TARGET'; values 'x', 'y' } }
                stages {
                    stage('InnerA') { when { environment name: 'TARGET', value: 'x' } steps { sh 'echo mx' } }
                    stage('InnerB') { when { environment name: 'TARGET', value: 'y' } steps { sh 'echo my' } }
                }
            }
        }
    }
}
"""
    res = _parse(src)
    s1, s2, fan, mat = res.pipeline.stages
    assert isinstance(s1.when, WhenEnv) and s1.when.value == "1"
    assert isinstance(s2.when, WhenEnv) and s2.when.value == "2"
    assert isinstance(fan.branches[0].when, WhenEnv) and fan.branches[0].when.value == "a"
    assert isinstance(fan.branches[1].when, WhenEnv) and fan.branches[1].when.value == "b"
    assert mat.blocked is True
    mat_when_findings = [
        f for f in res.findings if f.code == PB_WHEN and "Matrix inner stage 'Inner" in f.message
    ]
    assert len(mat_when_findings) == 2
    assert "InnerA" in mat_when_findings[0].message
    assert "InnerB" in mat_when_findings[1].message
    assert mat_when_findings[0].line < mat_when_findings[1].line


# ---------------------------------------------------------------------------
# 5. Exit 2, disabled jobs, preserved inventories, D2 & credential discovery
# ---------------------------------------------------------------------------


def test_cli_exit_2_disabled_jobs_no_evaluator_and_preserved_inventories(tmp_path: Path):
    lib_dir = tmp_path / "my-lib"
    (lib_dir / "vars").mkdir(parents=True)
    (lib_dir / "vars" / "greet.groovy").write_text("def call() { echo 'hi' }\n", encoding="utf-8")
    lib_map_path = tmp_path / "lib-map.json"
    lib_map_path.write_text(json.dumps({"schema_version": 1, "libraries": {"my-lib": {"path": "my-lib"}}}), encoding="utf-8")

    cred_map_path = tmp_path / "cred-map.json"
    cred_map_path.write_text(json.dumps({"schema_version": 1, "credentials": {"tok": {"secret": "GH_TOK"}}}), encoding="utf-8")

    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        "@Library('my-lib') _\n"
        "pipeline {\n"
        "  agent any\n"
        "  stages {\n"
        "    stage('Conditional') {\n"
        "      when { environment name: 'RUN', value: 'yes' }\n"
        "      steps {\n"
        "        greet()\n"
        "        withCredentials([string(credentialsId: 'tok', variable: 'TOK')]) {\n"
        "          sh 'echo ok'\n"
        "        }\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "out"
    assert main(["analyze", str(jf), "--library-map", str(lib_map_path), "--credential-map", str(cred_map_path)]) == 2
    assert main([
        "convert",
        str(jf),
        "--library-map",
        str(lib_map_path),
        "--credential-map",
        str(cred_map_path),
        "--secrets-ready",
        "--output",
        str(out_dir),
    ]) == 2

    wf = (out_dir / "workflow.yml").read_text(encoding="utf-8")
    assert "if: false" in wf
    assert "pipebridge_when.py" not in wf
    assert not (out_dir / "scripts" / "pipebridge_when.py").exists()

    # Inventories preserved through stage clearing
    analysis = analyze_source(
        jf.read_text(encoding="utf-8"),
        source_path=str(jf),
        credential_map=load_credential_map(cred_map_path),
        secrets_ready=True,
        library_map=load_library_map(lib_map_path),
    )
    assert any(b.credential_id == "tok" for b in analysis.credential_inventory.entries)
    assert any(c.name == "greet" for c in analysis.library_inventory.calls)

    # Credential discovery reports incomplete source_inventory_coverage while gated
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
        source_findings=analysis.findings,
    )
    assert artifacts.report_json["source_inventory_coverage"] == "incomplete"


# ---------------------------------------------------------------------------
# 6. Byte-identity for unaffected workflows
# ---------------------------------------------------------------------------


def test_unaffected_workflows_remain_byte_identical():
    py_build = REPO_ROOT / "examples" / "python-build"
    res_py = analyze_source((py_build / "Jenkinsfile").read_text(encoding="utf-8"), source_path=str(py_build / "Jenkinsfile"))
    assert generate_workflow(res_py, source_name="Jenkinsfile") == (py_build / "migration" / "workflow.yml").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 7. Parser-recovery regressions (unexpected token & over-depth parens)
# ---------------------------------------------------------------------------


def _nested_not_paren_env(depth: int) -> str:
    inner = "environment(name: 'K', value: 'V')"
    for _ in range(depth - 1):
        inner = f"not {{ {inner} }}"
    return inner


@pytest.mark.parametrize(
    "bad_when_expr",
    [
        "when { 123 }",
        f"when {{ {_nested_not_paren_env(21)} }}",
    ],
    ids=["unexpected-token-123", "over-depth-21-parenthesized-env"],
)
def test_when_recovery_preserves_later_stage_credentials_helpers_and_locations(
    tmp_path: Path, bad_when_expr: str
):
    lib_dir = tmp_path / "my-lib"
    (lib_dir / "vars").mkdir(parents=True)
    (lib_dir / "vars" / "greet.groovy").write_text("def call() { echo 'hi' }\n", encoding="utf-8")
    lib_map_path = tmp_path / "lib-map.json"
    lib_map_path.write_text(json.dumps({"schema_version": 1, "libraries": {"my-lib": {"path": "my-lib"}}}), encoding="utf-8")

    cred_map_path = tmp_path / "cred-map.json"
    cred_map_path.write_text(json.dumps({"schema_version": 1, "credentials": {"tok": {"secret": "GH_TOK"}}}), encoding="utf-8")

    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        "@Library('my-lib') _\n"
        "pipeline {\n"
        "  agent any\n"
        "  stages {\n"
        "    stage('BrokenWhen') {\n"
        f"      {bad_when_expr}\n"
        "      steps { sh 'echo skipped' }\n"
        "    }\n"
        "    stage('FollowUp') {\n"
        "      steps {\n"
        "        greet()\n"
        "        withCredentials([string(credentialsId: 'tok', variable: 'TOK')]) {\n"
        "          sh 'echo follow-up'\n"
        "        }\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )

    analysis = analyze_source(
        jf.read_text(encoding="utf-8"),
        source_path=str(jf),
        credential_map=load_credential_map(cred_map_path),
        secrets_ready=True,
        library_map=load_library_map(lib_map_path),
    )
    assert any(f.code == PB_WHEN for f in analysis.findings)
    st1, st2 = analysis.pipeline.stages
    assert st1.blocked is True
    assert st1.when is None
    assert st2.name == "FollowUp"
    assert st2.blocked is False
    assert st2.span == Span(line=9, col=5)
    assert len(st2.steps) == 2

    cred_entries = [b for b in analysis.credential_inventory.entries if b.credential_id == "tok"]
    assert len(cred_entries) == 1
    assert cred_entries[0].stage_name == "FollowUp"
    assert cred_entries[0].span == Span(line=12, col=9)

    lib_calls = [c for c in analysis.library_inventory.calls if c.name == "greet"]
    assert len(lib_calls) == 1
    assert (lib_calls[0].line, lib_calls[0].col) == (11, 9)
    assert st2.steps[1].span == Span(line=13, col=11)

    out_dir = tmp_path / "out"
    assert main([
        "convert",
        str(jf),
        "--library-map",
        str(lib_map_path),
        "--credential-map",
        str(cred_map_path),
        "--secrets-ready",
        "--output",
        str(out_dir),
    ]) == 2
    wf = (out_dir / "workflow.yml").read_text(encoding="utf-8")
    assert "if: false" in wf
    assert "echo follow-up" in wf
