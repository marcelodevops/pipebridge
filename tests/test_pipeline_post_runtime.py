import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.workflow import generate_workflow
from tests.test_post_inventory import source

POST = "cleanup { echo 'cleanup' }; success { echo 'success' }; failure { echo 'failure' }; always { sh 'false'; echo 'tail' }"


def test_pipeline_post_cli(tmp_path):
    path = tmp_path / "Jenkinsfile"
    path.write_text(source(POST))
    output = tmp_path / "migration"
    assert main(["convert", str(path), "--enable-pipeline-post", "--output", str(output)]) == 0
    job = yaml.safe_load((output / "workflow.yml").read_text())["jobs"]["migrated-pipeline"]
    checkout, body, always, tail, failure, success, cleanup = job["steps"]
    assert checkout["id"] == "pb_post_checkout" and "uses" in checkout
    assert "if" not in body
    assert [step["id"] for step in (always, tail, failure, success, cleanup)] == [
        "pb_pipeline_always_1", "pb_pipeline_always_2", "pb_pipeline_failure_1",
        "pb_pipeline_success_1", "pb_pipeline_cleanup_1",
    ]
    assert "steps.pb_post_checkout.outcome == 'success'" in always["if"]
    assert "steps.pb_pipeline_always_1.outcome == 'success'" in tail["if"]
    assert "&& (failure())" in failure["if"]
    assert "&& !(failure())" in success["if"]
    assert cleanup["if"] == always["if"]
    assert all("continue-on-error" not in step for step in job["steps"])


def test_both_opt_ins_required_for_combined_post():
    text = source(POST).replace("echo 'body' };", "echo 'body' }; post { always { echo 'stage' } };")
    for options in ({}, {"enable_stage_post": True}, {"enable_pipeline_post": True}):
        assert analyze_source(text, **options).conversion_blocked
    result = analyze_source(text, enable_stage_post=True, enable_pipeline_post=True)
    assert not result.conversion_blocked
    steps = yaml.safe_load(generate_workflow(result))["jobs"]["migrated-pipeline"]["steps"]
    ids = [step["id"] for step in steps]
    assert ids.index("pb_stage_1_always_1") < ids.index("pb_pipeline_always_1")


@pytest.mark.parametrize("text", [
    source("unstable { echo 'unsupported' }"),
    source(POST).replace("agent any", "agent any; environment { FOO = credentials('unmapped') }"),
    source(POST).replace("steps {", "when { expression { return true } }; steps {"),
    source("always { echo 'one' }; post { always { echo 'two' } }"),
])
def test_invalid_pipeline_post_keeps_disabled_draft(text):
    result = analyze_source(text, enable_pipeline_post=True)
    assert result.conversion_blocked and not result.pipeline_post_enabled
    assert generate_workflow(result) == generate_workflow(analyze_source(text))


def test_conditional_stage_body_gates_stage_post_and_keeps_pipeline_post(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "Jenkinsfile"
    text = source(POST).replace("agent any", "agent any; environment { RUN_STAGE = 'yes' }").replace(
        "steps { echo 'body' };",
        "environment { RUN_STAGE = 'no' }; "
        "when { environment name: 'RUN_STAGE', value: 'yes' }; "
        "steps { echo 'body'; echo 'second' }; post { always { echo 'stage' } };",
    )
    path.write_text(text)
    assert main(["convert", str(path), "--enable-stage-post", "--enable-pipeline-post",
                 "--output", "migration"]) == 0
    job = yaml.safe_load((tmp_path / "migration/workflow.yml").read_text())["jobs"]["migrated-pipeline"]
    assert job["env"] == {"RUN_STAGE": "yes"}
    steps = job["steps"]
    _, evaluator, first_body, second_body, stage_post, pipeline_post, *_ = steps
    assert first_body["if"] == second_body["if"] == f"${{{{ steps.{evaluator['id']}.outputs.run == 'true' }}}}"
    assert "steps.pb_stage_1_body_1.outcome == 'success'" in stage_post["if"]
    assert "steps.pb_post_checkout.outcome == 'success'" in pipeline_post["if"]
    assert first_body["env"] == second_body["env"] == stage_post["env"] == {"RUN_STAGE": "no"}
    assert "env" not in evaluator and "env" not in pipeline_post
    assert (tmp_path / "migration/scripts/pipebridge_when.py").is_file()
