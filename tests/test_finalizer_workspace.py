import json

import pytest

from pipebridge.model import JobGraph, JobNode
from pipebridge.workspace import (
    WorkspaceContractError,
    load_workspace_contract,
    validate_workspace_contract,
)


ENTRY = {"producer_job": "build-left", "source": "out/result.json", "destination": "left.json"}


def load(tmp_path, inputs):
    path = tmp_path / "workspace.json"
    path.write_text(json.dumps({
        "schema_version": 2,
        "isolated_jobs_acknowledged": True,
        "jobs": {"build-left": {"produces_stashes": [], "consumes_stashes": []}},
        "finalizer_inputs": inputs,
    }))
    return load_workspace_contract(path)


@pytest.mark.parametrize("inputs", [
    [dict(ENTRY, source="../result.json")],
    [dict(ENTRY, source="/out/result.json")],
    [dict(ENTRY, source="out/*.json")],
    [dict(ENTRY, source=r"out\result.json")],
    [dict(ENTRY, destination=".git")],
    [dict(ENTRY, destination="out/left.json")],
    [dict(ENTRY, producer_job="Invalid")],
    [ENTRY, dict(ENTRY, source="out/other.json")],
    [ENTRY] * 17,
])
def test_malformed_finalizer_inputs(tmp_path, inputs):
    with pytest.raises(WorkspaceContractError):
        load(tmp_path, inputs)


@pytest.mark.parametrize(("producer", "kind", "status"), [
    ("build-left", "parallel-branch", "validated_pending_emission"),
    ("unknown", "parallel-branch", "mismatch"),
    ("build-left", "sequential", "mismatch"),
    ("build-left", "matrix", "mismatch"),
])
def test_finalizer_contract_matches_graph_and_keeps_workflow_blocked(tmp_path, producer, kind, status):
    contract = load(tmp_path, [dict(ENTRY, producer_job=producer)])
    graph = JobGraph([JobNode("build-left", "Build / Left", kind)], is_legacy_sequential=False)
    findings, report = validate_workspace_contract(graph, None, contract)
    assert report["finalizer"]["status"] == status
    assert report["finalizer"]["inputs"] == [dict(ENTRY, producer_job=producer)]
    assert any(f.severity == "blocker" and f.code == "PB-WORKSPACE-TRANSFER" for f in findings)


def test_cli_reports_finalizer_inputs_without_emitting_an_artifact_transfer(tmp_path):
    import yaml

    from pipebridge.cli import main

    load(tmp_path, [ENTRY])
    jenkinsfile = tmp_path / "Jenkinsfile"
    jenkinsfile.write_text("""
pipeline {
    agent any
    stages {
        stage('Build') {
            parallel {
                stage('Left') { steps { echo 'build' } }
            }
        }
    }
    post { cleanup { echo 'cleanup' } }
}
""")
    output = tmp_path / "migration"
    assert main(["convert", str(jenkinsfile), "--workspace-contract",
                 str(tmp_path / "workspace.json"), "--output", str(output)]) == 2
    report = json.loads((output / "migration-report.json").read_text())
    assert report["workspace_contract"]["finalizer"]["status"] == "validated_pending_emission"
    assert ".pipebridge-finalizer/left.json" in (output / "migration-report.md").read_text()
    workflow = (output / "workflow.yml").read_text()
    assert all(job["if"] is False for job in yaml.safe_load(workflow)["jobs"].values())
    assert "actions/upload-artifact" not in workflow


def test_parallel_post_opt_in_emits_only_declared_transfers(tmp_path):
    import yaml

    from pipebridge.cli import main

    load(tmp_path, [ENTRY])
    jenkinsfile = tmp_path / "Jenkinsfile"
    jenkinsfile.write_text("""
pipeline {
    agent any
    stages {
        stage('Build') {
            parallel {
                stage('Left') { steps { sh 'mkdir out; printf ok > out/result.json' } }
            }
        }
    }
    post { cleanup { sh 'test -f .pipebridge-finalizer/left.json' } }
}
""")
    output = tmp_path / "migration"
    assert main(["convert", str(jenkinsfile), "--enable-pipeline-post", "--workspace-contract",
                 str(tmp_path / "workspace.json"), "--output", str(output)]) == 0
    jobs = yaml.safe_load((output / "workflow.yml").read_text())["jobs"]
    producer = jobs["build-left"]
    finalizer = jobs["pipebridge-finalizer"]
    assert finalizer["needs"] == ["build-left"]
    assert producer["steps"][-1]["uses"].startswith("actions/upload-artifact@")
    assert finalizer["steps"][1]["uses"].startswith("actions/download-artifact@")
    assert producer["steps"][-1]["with"]["name"] == finalizer["steps"][1]["with"]["name"]
    assert "steps.pb_finalizer_ready.outcome == 'success'" in finalizer["steps"][-1]["if"]


def test_mixed_pipeline_post_fans_in_and_accepts_sequential_producer(tmp_path):
    import yaml

    from pipebridge.cli import main

    jobs = ("prepare", "build-left", "build-right", "verify")
    contract = tmp_path / "workspace.json"
    contract.write_text(json.dumps({
        "schema_version": 2,
        "isolated_jobs_acknowledged": True,
        "jobs": {job: {"produces_stashes": [], "consumes_stashes": []} for job in jobs},
        "finalizer_inputs": [dict(ENTRY, producer_job="prepare")],
    }))
    jenkinsfile = tmp_path / "Jenkinsfile"
    jenkinsfile.write_text("""
pipeline {
    agent any
    environment { SCOPE = 'pipeline' }
    stages {
        stage('Prepare') { steps { sh 'mkdir out && printf ok > out/result.json' } }
        stage('Build') {
            parallel {
                stage('Left') { environment { SCOPE = 'branch' }; steps { echo 'left' } }
                stage('Right') { steps { echo 'right' } }
            }
        }
        stage('Verify') { steps { echo 'verify' } }
    }
    post { failure { sh 'test -f .pipebridge-finalizer/left.json' } }
}
""")
    output = tmp_path / "migration"
    assert main(["convert", str(jenkinsfile), "--enable-pipeline-post", "--workspace-contract",
                 str(contract), "--output", str(output)]) == 0
    emitted = yaml.safe_load((output / "workflow.yml").read_text())["jobs"]
    assert emitted["build-left"]["needs"] == "prepare"
    assert emitted["build-right"]["needs"] == "prepare"
    assert emitted["build-left"]["env"]["SCOPE"] == "pipeline"
    assert emitted["build-left"]["steps"][-1]["env"]["SCOPE"] == "branch"
    finalizer = emitted["pipebridge-finalizer"]
    assert "env" not in finalizer
    assert "SCOPE" not in finalizer["steps"][0]["env"]
    assert finalizer["steps"][-1]["env"] == {"SCOPE": "pipeline"}
    assert emitted["verify"]["needs"] == ["build-left", "build-right"]
    assert emitted["pipebridge-finalizer"]["needs"] == list(jobs)
    assert emitted["prepare"]["steps"][-1]["uses"].startswith("actions/upload-artifact@")
    assert all(not step.get("uses", "").startswith("actions/upload-artifact@")
               for job in jobs[1:] for step in emitted[job]["steps"])


@pytest.mark.parametrize(("fail_fast", "inputs", "expected_exit"), [
    ("false", [], 0),
    ("true", [], 2),
    ("false", [dict(ENTRY, producer_job="build")], 2),
])
def test_matrix_post_requires_completed_cells_and_rejects_matrix_producers(
    tmp_path, fail_fast, inputs, expected_exit,
):
    import yaml

    from pipebridge.cli import main

    contract = tmp_path / "workspace.json"
    contract.write_text(json.dumps({
        "schema_version": 2,
        "isolated_jobs_acknowledged": True,
        "jobs": {"build": {"produces_stashes": [], "consumes_stashes": []}},
        "finalizer_inputs": inputs,
    }))
    jenkinsfile = tmp_path / "Jenkinsfile"
    jenkinsfile.write_text(f"""
pipeline {{
    agent any
    stages {{
        stage('Build') {{
            failFast {fail_fast}
            matrix {{
                axes {{ axis {{ name 'TARGET'; values 'a', 'b' }} }}
                stages {{ stage('Build cell') {{ steps {{ sh 'echo "$TARGET"' }} }} }}
            }}
        }}
    }}
    post {{ cleanup {{ echo 'cleanup' }} }}
}}
""")
    output = tmp_path / "migration"
    assert main(["convert", str(jenkinsfile), "--enable-pipeline-post", "--workspace-contract",
                 str(contract), "--output", str(output)]) == expected_exit
    jobs = yaml.safe_load((output / "workflow.yml").read_text())["jobs"]
    if expected_exit:
        assert jobs["build"]["if"] is False
        assert "pipebridge-finalizer" not in jobs
    else:
        assert jobs["build"]["strategy"]["fail-fast"] is False
        assert jobs["pipebridge-finalizer"]["needs"] == ["build"]
        assert all("uses" not in step for step in jobs["pipebridge-finalizer"]["steps"])


@pytest.mark.parametrize(("inputs", "expected_exit"), [([], 0), ([ENTRY], 2)])
def test_conditional_parallel_body_can_skip_but_cannot_supply_required_input(
    tmp_path, monkeypatch, inputs, expected_exit,
):
    import yaml

    from pipebridge.cli import main

    monkeypatch.chdir(tmp_path)
    load(tmp_path, inputs)
    jenkinsfile = tmp_path / "Jenkinsfile"
    jenkinsfile.write_text("""
pipeline {
    agent any
    stages {
        stage('Build') {
            parallel {
                stage('Left') {
                    when { environment name: 'RUN_LEFT', value: 'yes' }
                    steps { sh 'false' }
                }
            }
        }
    }
    post { success { echo 'success' } }
}
""")
    output = tmp_path / "migration"
    assert main(["convert", str(jenkinsfile), "--enable-pipeline-post", "--workspace-contract",
                 str(tmp_path / "workspace.json"), "--output", "migration"]) == expected_exit
    jobs = yaml.safe_load((output / "workflow.yml").read_text())["jobs"]
    if expected_exit:
        assert jobs["build-left"]["if"] is False
        assert "pipebridge-finalizer" not in jobs
    else:
        branch = jobs["build-left"]
        assert "if" not in branch
        evaluator, body = branch["steps"][-2:]
        assert body["if"] == f"steps.{evaluator['id']}.outputs.run == 'true'"
        assert jobs["pipebridge-finalizer"]["needs"] == ["build-left"]
        assert (output / "scripts/pipebridge_when.py").is_file()


@pytest.mark.parametrize("pipeline_post", [False, True])
def test_top_level_stage_post_runs_inside_graph_job(tmp_path, pipeline_post):
    import yaml

    from pipebridge.cli import main

    contract = tmp_path / "workspace.json"
    payload = {
        "schema_version": 2 if pipeline_post else 1,
        "isolated_jobs_acknowledged": True,
        "jobs": {job: {"produces_stashes": [], "consumes_stashes": []}
                 for job in ("prepare", "build-left")},
    }
    if pipeline_post:
        payload["finalizer_inputs"] = []
    contract.write_text(json.dumps(payload))
    source = tmp_path / "Jenkinsfile"
    post = "post { failure { echo 'pipeline failure' } }" if pipeline_post else ""
    source.write_text(f"""
pipeline {{
    agent any
    stages {{
        stage('Prepare') {{
            steps {{ echo 'prepare' }}
            post {{ always {{ sh 'false' }} cleanup {{ echo 'stage cleanup' }} }}
        }}
        stage('Build') {{
            parallel {{ stage('Left') {{ steps {{ echo 'left' }} }} }}
        }}
    }}
    {post}
}}
""")
    args = ["convert", str(source), "--workspace-contract", str(contract),
            "--output", str(tmp_path / "out")]
    if pipeline_post:
        args.append("--enable-pipeline-post")
    assert main(args) == 2
    assert main([*args, "--enable-stage-post", "--force"]) == 0
    jobs = yaml.safe_load((tmp_path / "out/workflow.yml").read_text())["jobs"]
    assert jobs["build-left"]["needs"] == "prepare"
    assert [step["id"] for step in jobs["prepare"]["steps"][1:]] == [
        "pb_stage_1_body_1", "pb_stage_1_always_1", "pb_stage_1_cleanup_1",
    ]
    assert ("pipebridge-finalizer" in jobs) == pipeline_post


def test_parallel_stage_post_stays_in_its_branch(tmp_path):
    import yaml

    from pipebridge.cli import main

    contract = tmp_path / "workspace.json"
    contract.write_text(json.dumps({
        "schema_version": 1,
        "isolated_jobs_acknowledged": True,
        "jobs": {job: {"produces_stashes": [], "consumes_stashes": []}
                 for job in ("build-left", "build-right")},
    }))
    jenkinsfile = tmp_path / "Jenkinsfile"
    jenkinsfile.write_text("""
pipeline {
    agent any
    stages {
        stage('Build') {
            parallel {
                stage('Left') {
                    environment { SCOPE = 'left' }
                    steps { echo 'left' }
                    post { cleanup { sh 'test "$SCOPE" = left' } }
                }
                stage('Right') { steps { echo 'right' } }
            }
        }
    }
}
""")
    output = tmp_path / "migration"
    args = ["convert", str(jenkinsfile), "--workspace-contract", str(contract), "--output", str(output)]
    assert main(args) == 2
    assert main([*args, "--enable-stage-post", "--force"]) == 0
    jobs = yaml.safe_load((output / "workflow.yml").read_text())["jobs"]
    assert set(jobs) == {"build-left", "build-right"}
    body, cleanup = jobs["build-left"]["steps"][-2:]
    assert body["id"] == "pb_stage_1_body_1"
    assert cleanup["id"] == "pb_stage_1_cleanup_1"
    assert cleanup["env"] == {"SCOPE": "left"}
    assert "steps.pb_stage_1_body_1.outcome" in cleanup["if"]
    assert len(jobs["build-right"]["steps"]) == 2


def test_matrix_inner_stage_post_keeps_axis_and_stage_scope(tmp_path):
    import yaml

    from pipebridge.cli import main

    contract = tmp_path / "workspace.json"
    contract.write_text(json.dumps({
        "schema_version": 1,
        "isolated_jobs_acknowledged": True,
        "jobs": {"build": {"produces_stashes": [], "consumes_stashes": []}},
    }))
    jenkinsfile = tmp_path / "Jenkinsfile"
    jenkinsfile.write_text("""
pipeline {
    agent any
    stages {
        stage('Build') {
            matrix {
                axes { axis { name 'TARGET'; values 'a', 'b' } }
                stages {
                    stage('Cell') {
                        environment { SCOPE = 'cell' }
                        steps { echo 'cell' }
                        post { cleanup { sh 'test "$SCOPE" = cell && test -n "$TARGET"' } }
                    }
                }
            }
        }
    }
}
""")
    output = tmp_path / "migration"
    args = ["convert", str(jenkinsfile), "--workspace-contract", str(contract), "--output", str(output)]
    assert main(args) == 2
    assert main([*args, "--enable-stage-post", "--force"]) == 0
    job = yaml.safe_load((output / "workflow.yml").read_text())["jobs"]["build"]
    assert job["strategy"]["fail-fast"] is False
    assert job["env"]["TARGET"] == "${{ matrix.TARGET }}"
    body, cleanup = job["steps"][-2:]
    assert body["env"] == cleanup["env"] == {"SCOPE": "cell"}
    assert f"steps.{body['id']}.outcome" in cleanup["if"]
