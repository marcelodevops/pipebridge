"""Tests for Slice 2 of docs/when-translation-design.md: conditional stash validation."""

from __future__ import annotations

import json
from pathlib import Path

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.credentials import load_credential_map
from pipebridge.findings import (
    PB_CRED_MAP,
    PB_LIB_CALL,
    PB_STASH_AMBIGUOUS,
    PB_STASH_CONDITIONAL,
    PB_STASH_MISSING,
    PB_WHEN,
    PB_WORKSPACE_TRANSFER,
)
from pipebridge.librarymap import load_library_map
from pipebridge.workflow import generate_workflow
from pipebridge.workspace import load_workspace_contract

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_same_stage_conditional_stash_and_unstash_allowed_without_resurrecting_steps(tmp_path: Path):
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        "pipeline {\n"
        "  agent any\n"
        "  stages {\n"
        "    stage('Conditional') {\n"
        "      when { environment name: 'RUN', value: 'yes' }\n"
        "      steps {\n"
        "        sh 'echo hi > out.txt'\n"
        "        stash name: 'art', includes: 'out.txt'\n"
        "        unstash 'art'\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    res = analyze_source(jf.read_text(encoding="utf-8"), source_path=str(jf))
    codes = [f.code for f in res.findings if f.severity == "blocker"]
    assert codes == [PB_WHEN]
    st = res.pipeline.stages[0]
    assert st.blocked is True
    assert st.when_gated_only is True
    assert st.steps == []
    assert [s.kind for s in st.stash_analysis_steps] == ["stash", "unstash"]


def test_later_stage_and_identical_when_consumers_blocked_with_pb_stash_conditional(tmp_path: Path):
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        "pipeline {\n"
        "  agent any\n"
        "  stages {\n"
        "    stage('Produce') {\n"
        "      when { environment name: 'RUN', value: 'yes' }\n"
        "      steps {\n"
        "        sh 'echo a > a.txt'\n"
        "        stash name: 'art', includes: 'a.txt'\n"
        "      }\n"
        "    }\n"
        "    stage('ConsumeIdentical') {\n"
        "      when { environment name: 'RUN', value: 'yes' }\n"
        "      steps {\n"
        "        unstash 'art'\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    assert main(["convert", str(jf), "--output", str(out)]) == 2
    rep = json.loads((out / "migration-report.json").read_text(encoding="utf-8"))
    cond_findings = [f for f in rep["findings"] if f["code"] == PB_STASH_CONDITIONAL]
    assert len(cond_findings) == 1
    cf = cond_findings[0]
    assert cf["line"] == 14
    assert "Produce" in cf["message"]
    assert ":8:" in cf["message"]
    md = (out / "migration-report.md").read_text(encoding="utf-8")
    assert "PB-STASH-CONDITIONAL" in md
    wf = (out / "workflow.yml").read_text(encoding="utf-8")
    assert "if: false" in wf
    assert "pipebridge_when.py" not in wf


def test_cross_job_conditional_producer_blocked_with_pb_stash_conditional(tmp_path: Path):
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        "pipeline {\n"
        "  agent any\n"
        "  stages {\n"
        "    stage('Fanout') {\n"
        "      parallel {\n"
        "        stage('BranchA') {\n"
        "          when { environment name: 'A', value: '1' }\n"
        "          steps { stash name: 'part', includes: 'a.txt' }\n"
        "        }\n"
        "        stage('BranchB') {\n"
        "          steps { sh 'echo b' }\n"
        "        }\n"
        "      }\n"
        "    }\n"
        "    stage('Downstream') {\n"
        "      steps { unstash 'part' }\n"
        "    }\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    contract_path = tmp_path / "workspace-contract.json"
    contract_path.write_text(
        json.dumps({
            "schema_version": 1,
            "isolated_jobs_acknowledged": True,
            "jobs": {
                "fanout-brancha": {"produces_stashes": ["part"], "consumes_stashes": []},
                "fanout-branchb": {"produces_stashes": [], "consumes_stashes": []},
                "downstream": {"produces_stashes": [], "consumes_stashes": ["part"]},
            },
        }),
        encoding="utf-8",
    )
    contract = load_workspace_contract(contract_path)
    res = analyze_source(jf.read_text(encoding="utf-8"), source_path=str(jf), workspace_contract=contract)
    cond = [f for f in res.findings if f.code == PB_STASH_CONDITIONAL]
    assert len(cond) == 1
    assert cond[0].line == 16
    assert "fanout-brancha" in cond[0].message
    assert "BranchA" in cond[0].message


def test_repeated_stage_names_and_same_line_definitions():
    src = """pipeline {
    agent any
    stages {
        stage('Dup') { when { environment name: 'X', value: '1' } steps { stash name: 's1', includes: 'a.txt' } } stage('Dup') { steps { unstash 's1' } }
    }
}
"""
    res = analyze_source(src, source_path="Jenkinsfile")
    cond = [f for f in res.findings if f.code == PB_STASH_CONDITIONAL]
    assert len(cond) == 1
    assert cond[0].line == 4
    assert cond[0].col > 100
    assert ":4:" in cond[0].message


def test_postlude_helper_producer_and_shared_library_consumer_provenance_and_inventories(tmp_path: Path):
    lib_dir = tmp_path / "my-lib"
    (lib_dir / "vars").mkdir(parents=True)
    (lib_dir / "vars" / "consumeArt.groovy").write_text(
        "def call() { unstash 'helper-art' }\n", encoding="utf-8"
    )
    lib_map_path = tmp_path / "lib-map.json"
    lib_map_path.write_text(
        json.dumps({"schema_version": 1, "libraries": {"my-lib": {"path": "my-lib"}}}),
        encoding="utf-8",
    )
    cred_map_path = tmp_path / "cred-map.json"
    cred_map_path.write_text(
        json.dumps({"schema_version": 1, "credentials": {"tok": {"secret": "GH_TOK"}}}),
        encoding="utf-8",
    )

    jf = tmp_path / "Jenkinsfile"
    jf.write_text(
        "@Library('my-lib') _\n"
        "pipeline {\n"
        "  agent any\n"
        "  stages {\n"
        "    stage('CondHelper') {\n"
        "      when { environment name: 'DO', value: '1' }\n"
        "      steps {\n"
        "        makeArt()\n"
        "        withCredentials([string(credentialsId: 'tok', variable: 'TOK')]) {\n"
        "          sh 'echo cred'\n"
        "        }\n"
        "      }\n"
        "    }\n"
        "    stage('LibConsume') {\n"
        "      steps {\n"
        "        consumeArt()\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "}\n"
        "def makeArt() {\n"
        "  stash name: 'helper-art', includes: 'dist/**'\n"
        "}\n",
        encoding="utf-8",
    )

    out = tmp_path / "out"
    assert (
        main([
            "convert",
            str(jf),
            "--library-map",
            str(lib_map_path),
            "--credential-map",
            str(cred_map_path),
            "--secrets-ready",
            "--output",
            str(out),
        ])
        == 2
    )
    rep = json.loads((out / "migration-report.json").read_text(encoding="utf-8"))
    cond = [f for f in rep["findings"] if f["code"] == PB_STASH_CONDITIONAL]
    assert len(cond) == 1
    assert cond[0]["source_path"].endswith("consumeArt.groovy")
    assert len(cond[0]["call_chain"]) >= 1
    assert "makeArt" in cond[0]["message"]
    assert "call chain:" in cond[0]["message"]

    md = (out / "migration-report.md").read_text(encoding="utf-8")
    assert "PB-STASH-CONDITIONAL" in md
    assert "**Call chain:**" in md

    # Inventories survive clearing
    analysis = analyze_source(
        jf.read_text(encoding="utf-8"),
        source_path=str(jf),
        library_map=load_library_map(lib_map_path),
        credential_map=load_credential_map(cred_map_path),
        secrets_ready=True,
    )
    assert any(b.credential_id == "tok" for b in analysis.credential_inventory.entries)
    assert any(c.name == "consumeArt" for c in analysis.library_inventory.calls)


def test_unrelated_blocker_producer_not_counted_and_existing_stash_rules_preserved():
    # 1. Stage with unrelated blocker (PB-SCRIPT) + when: producer is NOT counted as usable.
    src_invalid = """pipeline {
    agent any
    stages {
        stage('InvalidProd') {
            when { environment name: 'A', value: '1' }
            steps {
                script { println 'bad' }
                stash name: 'dead', includes: 'a.txt'
            }
        }
        stage('Consume') {
            steps { unstash 'dead' }
        }
    }
}
"""
    res_invalid = analyze_source(src_invalid, source_path="Jenkinsfile")
    codes_invalid = {f.code for f in res_invalid.findings if f.severity == "blocker"}
    assert PB_STASH_CONDITIONAL not in codes_invalid
    assert PB_LIB_CALL in codes_invalid

    # 2. Duplicate stash across conditional and unconditional stages preserves PB-LIB-CALL.
    src_dup = """pipeline {
    agent any
    stages {
        stage('Cond') {
            when { environment name: 'A', value: '1' }
            steps { stash name: 'dup', includes: 'a.txt' }
        }
        stage('Uncond') {
            steps { stash name: 'dup', includes: 'b.txt' }
        }
    }
}
"""
    res_dup = analyze_source(src_dup, source_path="Jenkinsfile")
    assert any(f.code == PB_LIB_CALL and "already used" in f.message for f in res_dup.findings)

    # 3. Matrix inner-stage conditional producer -> downstream job preserves PB-STASH-AMBIGUOUS,
    #    while inner-stage conditional producer -> later inner stage emits PB-STASH-CONDITIONAL.
    src_mat = """pipeline {
    agent any
    stages {
        stage('Mat') {
            matrix {
                axes { axis { name 'X'; values '1', '2' } }
                stages {
                    stage('InnerProd') {
                        when { environment name: 'X', value: '1' }
                        steps { stash name: 'm', includes: 'a.txt' }
                    }
                    stage('InnerCons') {
                        steps { unstash 'm' }
                    }
                }
            }
        }
        stage('After') {
            steps { unstash 'm' }
        }
    }
}
"""
    res_mat = analyze_source(src_mat, source_path="Jenkinsfile")
    mat_codes = {f.code for f in res_mat.findings}
    assert PB_WORKSPACE_TRANSFER in mat_codes
    assert PB_STASH_CONDITIONAL in mat_codes
    assert PB_STASH_AMBIGUOUS in mat_codes


def test_unaffected_workflows_and_reports_unchanged():
    py_build = REPO_ROOT / "examples" / "python-build"
    res_py = analyze_source(
        (py_build / "Jenkinsfile").read_text(encoding="utf-8"),
        source_path=str(py_build / "Jenkinsfile"),
    )
    assert generate_workflow(res_py, source_name="Jenkinsfile") == (
        py_build / "migration" / "workflow.yml"
    ).read_text(encoding="utf-8")


def test_conditional_producer_with_unmapped_credential_is_unusable_sequential_and_graph(
    tmp_path: Path,
):
    # 1. Sequential: conditional producer with unmapped credential -> consumer gets PB-LIB-CALL,
    #    NOT PB-STASH-CONDITIONAL.
    seq_src = """pipeline {
    agent any
    stages {
        stage('CondUnmappedCred') {
            when { environment name: 'RUN', value: 'yes' }
            steps {
                withCredentials([string(credentialsId: 'unmapped-tok', variable: 'TOK')]) {
                    sh 'echo secret > art.txt'
                }
                stash name: 'art', includes: 'art.txt'
            }
        }
        stage('Consume') {
            steps { unstash 'art' }
        }
    }
}
"""
    res_seq = analyze_source(seq_src, source_path="Jenkinsfile")
    seq_codes = {f.code for f in res_seq.findings if f.severity == "blocker"}
    assert PB_CRED_MAP in seq_codes
    assert PB_STASH_CONDITIONAL not in seq_codes
    assert PB_LIB_CALL in seq_codes
    assert res_seq.pipeline.stages[0].when_gated_only is False

    # 2. Multi-job (parallel): conditional producer with unmapped credential -> downstream
    #    consumer gets PB-STASH-MISSING, NOT PB-STASH-CONDITIONAL.
    par_src = """pipeline {
    agent any
    stages {
        stage('Fanout') {
            parallel {
                stage('BranchA') {
                    when { environment name: 'RUN', value: 'yes' }
                    steps {
                        withCredentials([string(credentialsId: 'unmapped-tok', variable: 'TOK')]) {
                            sh 'echo secret > part.txt'
                        }
                        stash name: 'part', includes: 'part.txt'
                    }
                }
                stage('BranchB') {
                    steps { sh 'echo b' }
                }
            }
        }
        stage('Downstream') {
            steps { unstash 'part' }
        }
    }
}
"""
    contract_path = tmp_path / "workspace-contract.json"
    contract_path.write_text(
        json.dumps({
            "schema_version": 1,
            "isolated_jobs_acknowledged": True,
            "jobs": {
                "fanout-brancha": {"produces_stashes": ["part"], "consumes_stashes": []},
                "fanout-branchb": {"produces_stashes": [], "consumes_stashes": []},
                "downstream": {"produces_stashes": [], "consumes_stashes": ["part"]},
            },
        }),
        encoding="utf-8",
    )
    res_par = analyze_source(
        par_src,
        source_path="Jenkinsfile",
        workspace_contract=load_workspace_contract(contract_path),
    )
    par_codes = {f.code for f in res_par.findings if f.severity == "blocker"}
    assert PB_CRED_MAP in par_codes
    assert PB_STASH_CONDITIONAL not in par_codes
    assert PB_STASH_MISSING in par_codes
    assert res_par.pipeline.stages[0].branches[0].when_gated_only is False
