"""Static parameter definitions remain blocked and opaque on unsupported input."""
import json

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.reporting import build_report, render_markdown_report
from pipebridge.workflow import generate_workflow


def source(declarations):
    return """pipeline {
    agent any
    parameters {
""" + declarations + """
    }
    stages {
        stage('Build') { steps { sh 'echo consumer-marker' } }
    }
}
"""


def inventory(text):
    result = analyze_source(text)
    assert result.conversion_blocked
    assert any(f.code == "PB-PARAM" for f in result.findings)
    workflow = generate_workflow(result)
    assert all(j["if"] is False for j in yaml.safe_load(workflow)["jobs"].values())
    assert "consumer-marker" not in workflow and "inputs:" not in workflow
    report = build_report(result, "Jenkinsfile", None)
    assert report["parameters"]["conversion_enabled"] is False
    assert report["parameters"]["runtime_verification"] == "not_performed"
    return report


def test_typed_inventory_retains_false_empty_and_choice_order():
    report = inventory(source("""        string(name: 'EMPTY', defaultValue: '', description: 'empty')
        string(name: 'TEXT', defaultValue: 'false')
        booleanParam(name: 'FLAG', defaultValue: false)
        choice(description: 'choose', choices: ['3.10', 'true', 'null'], name: 'MODE')"""))
    items = report["parameters"]["sections"][0]["declarations"]
    assert [p["name"] for p in items] == ["EMPTY", "TEXT", "FLAG", "MODE"]
    assert [p["default"] for p in items] == ["", "false", False, "3.10"]
    assert items[2]["default"] is False
    assert items[3]["choices"] == ["3.10", "true", "null"]
    assert items[0]["source_line"] == 4
    assert "Parameter inventory (review only)" in render_markdown_report(report)


def test_multiline_named_arguments_comments_semicolon_and_unicode():
    r = inventory(source("""        string(
            description: 'résumé', // comment
            name: 'TEXT',
            defaultValue: ' Unicode '
        ); booleanParam(name: 'FLAG', defaultValue: true)
"""))
    items = r["parameters"]["sections"][0]["declarations"]
    assert items[0]["description"] == "résumé"
    assert items[0]["default"] == " Unicode "
    assert items[1]["default"] is True


@pytest.mark.parametrize("body", [
    "password(name: 'PASSWORD', defaultValue: 'THIS_MUST_NOT_LEAK')",
    "string(name: 'GOOD', defaultValue: 'THIS_MUST_NOT_LEAK'); password(name: 'PASS', defaultValue: 'THIS_MUST_NOT_LEAK')",
    "string(name: 'X')",
    "string(name: 'X', defaultValue: env.DYNAMIC)",
    'string(name: "X", defaultValue: "${env.DYNAMIC}")',
    "string(name: 'X', defaultValue: '${{ secrets.TOKEN }}')",
    "booleanParam(name: 'X', defaultValue: 'false')",
    "choice(name: 'X', choices: [])",
    "choice(name: 'X', choices: ['a','a'])",
    "choice(name: 'X', choices: [''])",
    "string(name: 'X', defaultValue: 'a', trim: true)",
    "string(name: 'X', name: 'Y', defaultValue: 'a')",
    "string(name: 'X', defaultValue: 'a'); booleanParam(name: 'x', defaultValue: true)",
    "string(name: 'bad-name', defaultValue: 'a')",
    "string(name: 'X', defaultValue: 'a') booleanParam(name: 'Y', defaultValue: true)",
    "string(name: 'X', defaultValue: 'a',)",
    r'string(name: "X", defaultValue: "\uD800")',
    "string(name: 'X', defaultValue: '" + "x" * 1025 + "')",
    "script { string(name: 'X', defaultValue: 'THIS_MUST_NOT_LEAK') }",
    "",
    "\n".join(f"string(name: 'P{i}', defaultValue: 'x')" for i in range(11)),
    "choice(name: 'X', choices: [" + ",".join(f"'{i}'" for i in range(33)) + "])",
])
def test_invalid_sections_are_atomic_and_never_capture_unsupported_values(body):
    report = inventory(source(body))
    section, = report["parameters"]["sections"]
    assert section["issue"]
    assert section["declarations"] == []
    assert "THIS_MUST_NOT_LEAK" not in json.dumps(report)


def test_duplicate_parameter_sections_block_and_discard_inventory():
    report = inventory(source("string(name: 'X', defaultValue: 'v')").replace(
        "stages {", "parameters { booleanParam(name: 'Y', defaultValue: true) }\n    stages {"))
    assert len(report["parameters"]["sections"]) == 2
    assert all(s["issue"] == "duplicate parameters section" and not s["declarations"]
               for s in report["parameters"]["sections"])


def test_no_parameter_report_key_for_unrelated_pipeline():
    text = """pipeline { agent any; stages { stage('Build') { steps { sh 'echo x' } } } }"""
    assert "parameters" not in build_report(analyze_source(text), "Jenkinsfile", None)
