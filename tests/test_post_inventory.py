"""Static post inventory preserves the disabled workflow and opaque bodies."""
import json

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.reporting import build_report, render_markdown_report
from pipebridge.workflow import generate_workflow


def source(body, *, stage=False):
    section = "post { " + body + " }"
    stage_post = section if stage else ""
    pipeline_post = "" if stage else section
    return ("pipeline { agent any; stages { stage('Build') { steps { echo 'body' }; "
            + stage_post + " } }; " + pipeline_post + " }")


def inventory(text):
    result = analyze_source(text)
    assert result.conversion_blocked
    assert any(f.code == "PB-POST" for f in result.findings)
    workflow = generate_workflow(result)
    assert all(j["if"] is False for j in yaml.safe_load(workflow)["jobs"].values())
    report = build_report(result, "Jenkinsfile", None)
    assert report["post"]["conversion_enabled"] is False
    assert report["post"]["runtime_verification"] == "not_performed"
    assert "Post inventory (review only)" in render_markdown_report(report)
    return report["post"]["sections"]


@pytest.mark.parametrize("stage", [False, True])
def test_direct_post_shape_source_order_and_no_command_text(stage):
    sections = inventory(source("cleanup { echo 'PRIVATE_POST' }; success { sh('PRIVATE_POST'); echo 'PRIVATE_POST' }; always { echo 'PRIVATE_POST' }; failure { echo 'PRIVATE_POST' }", stage=stage))
    section, = sections
    assert section["scope"] == ("stage" if stage else "pipeline")
    assert (section["owner_line"] is not None) == stage
    assert section["issue"] is None
    assert [c["kind"] for c in section["conditions"]] == ["cleanup", "success", "always", "failure"]
    assert [s["kind"] for s in section["conditions"][1]["steps"]] == ["sh", "echo"]
    assert "PRIVATE_POST" not in json.dumps(sections)


@pytest.mark.parametrize("body", [
    "changed { echo 'PRIVATE_POST' }", "fixed { echo 'PRIVATE_POST' }",
    "regression { echo 'PRIVATE_POST' }", "aborted { echo 'PRIVATE_POST' }",
    "unstable { echo 'PRIVATE_POST' }", "unsuccessful { echo 'PRIVATE_POST' }",
    "always { echo 'PRIVATE_POST' }; always { echo 'PRIVATE_POST' }",
    "always { echo 'PRIVATE_POST'; withCredentials([string(credentialsId: 'PRIVATE_POST', variable: 'X')]) { sh 'PRIVATE_POST' } }",
    "always { script { echo 'PRIVATE_POST' } }",
    "always { echo params.X }", 'always { echo "${env.X}" }',
    "always { echo 'PRIVATE_POST' + 'x' }",
    "always { echo 'PRIVATE_POST' echo 'x' }",
    "always { echo('PRIVATE_POST', 'x') }",
    "always { echo '${{ secrets.PRIVATE_POST }}' }",
    "always { }", "", "always; { echo 'PRIVATE_POST' }",
    "always { " + "; ".join("echo 'PRIVATE_POST'" for _ in range(33)) + " }",
    "always { echo '" + "x"*16385 + "' }",
])
def test_invalid_sections_atomic_and_opaque(body):
    section, = inventory(source(body))
    assert section["issue"]
    assert section["conditions"] == []
    assert "PRIVATE_POST" not in json.dumps(section)


def test_duplicate_pipeline_post_invalidates_both_sections():
    text = source("always { echo 'x' }").replace("post { always { echo 'x' } }",
                        "post { always { echo 'x' } }; post { cleanup { echo 'y' } }")
    sections = inventory(text)
    assert len(sections) == 2
    assert all(s["issue"] == "duplicate post section" and not s["conditions"] for s in sections)


def test_unrelated_pipeline_has_no_post_report():
    result = analyze_source("pipeline { agent any; stages { stage('Build') { steps { echo 'x' } } } }")
    assert not result.conversion_blocked
    assert "post" not in build_report(result, "Jenkinsfile", None)


def test_complex_blocked_pipeline_preserves_legacy_report_shape():
    text = source("always { echo 'x' }").replace("agent any", "agent none")
    result = analyze_source(text)
    assert result.conversion_blocked
    assert result.post_sections
    assert "post" not in build_report(result, "Jenkinsfile", None)
