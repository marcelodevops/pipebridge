import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.reporting import build_report
from pipebridge.workflow import generate_workflow
from tests.test_post_inventory import source


POST = "cleanup { echo 'cleanup' }; success { echo 'success' }; failure { echo 'failure' }; always { sh 'false'; echo 'skipped' }"


def test_stage_post_generation_and_order(tmp_path):
    text = source(POST, stage=True)
    result = analyze_source(text, enable_stage_post=True)
    assert result.stage_post_enabled and not result.conversion_blocked
    report = build_report(result, "Jenkinsfile", None)
    assert report["post"]["conversion_enabled"] is True
    assert "text" not in report["post"]["sections"][0]["conditions"][0]["steps"][0]
    path = tmp_path / "Jenkinsfile"
    path.write_text(text)
    output = tmp_path / "out"
    assert main(["convert", str(path), "--enable-stage-post", "--output", str(output)]) == 0
    workflow = yaml.safe_load((output / "workflow.yml").read_text())
    job = workflow["jobs"]["migrated-pipeline"]
    assert "if" not in job
    checkout, body, first, follow, failure, success, cleanup = job["steps"]
    assert "uses" in checkout and "if" not in body
    assert [step["id"] for step in job["steps"][1:]] == [
        "pb_stage_1_body_1", "pb_stage_1_always_1", "pb_stage_1_always_2",
        "pb_stage_1_failure_1", "pb_stage_1_success_1", "pb_stage_1_cleanup_1",
    ]
    assert "steps.pb_stage_1_always_1.outcome == 'success'" in follow["if"]
    assert "steps.pb_stage_1_always_1.outcome == 'failure'" in failure["if"]
    assert "steps.pb_stage_1_failure_1.outcome == 'failure'" in success["if"]
    assert cleanup["if"] == first["if"]
    assert all("continue-on-error" not in step for step in job["steps"])


@pytest.mark.parametrize("text", [
    source(POST),
    source("unstable { echo 'unsupported' }", stage=True),
    source("always { echo 'first' } }; post { always { echo 'second' }", stage=True),
    source(POST, stage=True).replace("agent any", "agent any; environment { FOO = credentials('unmapped') }"),
    source(POST, stage=True).replace("steps {", "when { expression { return true } }; steps {"),
])
def test_unsupported_shape_uses_original_disabled_draft(text):
    result = analyze_source(text, enable_stage_post=True)
    assert not result.stage_post_enabled and result.conversion_blocked
    assert generate_workflow(result) == generate_workflow(analyze_source(text))


def test_default_mode_discards_post_text():
    result = analyze_source(source(POST, stage=True))
    assert result.conversion_blocked
    assert all(step.text is None for item in result.post_sections
               for condition in item.conditions for step in condition.steps)
