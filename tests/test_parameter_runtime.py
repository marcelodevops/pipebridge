"""Executable dispatch guard and strict opt-in boundaries."""
import json
import os
import subprocess

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.reporting import build_report
from pipebridge.workflow import generate_workflow
from tests.test_parameter_inventory import source

DECLARATIONS = """string(name: 'TEXT', defaultValue: '')
booleanParam(name: 'FLAG', defaultValue: false)
choice(name: 'MODE', choices: ['3.10', 'true'])"""
SOURCE = source(DECLARATIONS).replace("echo consumer-marker", 'printf "%s" "$TEXT"')


def generated(text=SOURCE):
    result = analyze_source(text, enable_parameters=True)
    assert result.parameters_enabled and not result.conversion_blocked
    return yaml.safe_load(generate_workflow(result)), result


def test_dispatch_schema_and_step_environment_only():
    workflow, result = generated()
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert inputs["TEXT"]["default"] == ""
    assert inputs["FLAG"]["default"] is False
    assert inputs["MODE"]["options"] == ["3.10", "true"]
    job = workflow["jobs"]["migrated-pipeline"]
    guard, checkout, consumer = job["steps"]
    assert "env" not in job and "env" not in checkout
    assert "Validate" in guard["name"]
    assert consumer["env"] == {n: "${{ inputs." + n + " }}" for n in inputs}
    assert "${{" not in consumer["run"] and "${{" not in guard["run"]
    assert build_report(result, "Jenkinsfile", None)["parameters"]["conversion_enabled"]


def guard_run(values, raw, event="workflow_dispatch"):
    workflow, _ = generated()
    guard = workflow["jobs"]["migrated-pipeline"]["steps"][0]
    return subprocess.run(["bash", "-eo", "pipefail", "-c", guard["run"]],
        env={**os.environ, "PIPEBRIDGE_EVENT": event,
             "PIPEBRIDGE_INPUTS_JSON": json.dumps(values),
             "PIPEBRIDGE_EVENT_INPUTS_JSON": json.dumps(raw)},
        text=True, capture_output=True)


@pytest.mark.parametrize("value", ["", '$(touch nope); "quote" `id`', " 雪 false ", "${{ secrets.FAKE }}"])
@pytest.mark.parametrize("flag", [False, True])
def test_exact_input_data_and_boolean(value, flag):
    values = dict(TEXT=value, FLAG=flag, MODE="3.10")
    raw = dict(values, FLAG=str(flag).lower())
    outcome = guard_run(values, raw)
    assert outcome.returncode == 0, outcome.stderr
    workflow, _ = generated()
    consumer = workflow["jobs"]["migrated-pipeline"]["steps"][-1]
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", consumer["run"]],
                            env={**os.environ, **raw}, text=True, capture_output=True)
    assert result.returncode == 0 and result.stdout == value


@pytest.mark.parametrize("values,raw,event", [
    (dict(TEXT="", FLAG=False, MODE="3.10"), dict(FLAG="false", MODE="3.10"), "workflow_dispatch"),
    (dict(TEXT="", FLAG="false", MODE="3.10"), dict(TEXT="", FLAG="false", MODE="3.10"), "workflow_dispatch"),
    (dict(TEXT="", FLAG=False, MODE="bad"), dict(TEXT="", FLAG="false", MODE="bad"), "workflow_dispatch"),
    (dict(TEXT="", FLAG=False, MODE="3.10"), dict(TEXT="", FLAG="true", MODE="3.10"), "workflow_dispatch"),
    (dict(TEXT="\n", FLAG=False, MODE="3.10"), dict(TEXT="\n", FLAG="false", MODE="3.10"), "workflow_dispatch"),
    (dict(TEXT="雪"*400, FLAG=False, MODE="3.10"), dict(TEXT="雪"*400, FLAG="false", MODE="3.10"), "workflow_dispatch"),
    (dict(TEXT="", FLAG=False, MODE="3.10"), dict(TEXT="", FLAG="false", MODE="3.10"), "push"),
    (dict(TEXT="", FLAG=False, MODE="3.10", EXTRA="x"), dict(TEXT="", FLAG="false", MODE="3.10", EXTRA="x"), "workflow_dispatch"),
])
def test_guard_fails_without_echoing_inputs(values, raw, event):
    outcome = guard_run(values, raw, event)
    assert outcome.returncode != 0
    assert outcome.stderr == "Invalid workflow dispatch inputs\n"


@pytest.mark.parametrize("text", [
    source("string(name: 'PATH', defaultValue: 'x')"),
    source("string(name: 'BASH_ENV', defaultValue: 'x')"),
    source("string(name: 'PIPEBRIDGE_EVENT', defaultValue: 'x')"),
    SOURCE.replace("agent any", "agent { label 'linux' }"),
    SOURCE.replace("agent any", "agent any\n environment { TEXT = 'collision' }"),
    SOURCE.replace("steps {", "environment { OTHER = 'x' } steps {"),
    SOURCE.replace("steps {", "when { branch 'main' } steps {"),
    SOURCE.replace("stages {", "triggers { cron('H * * * *') } stages {"),
    SOURCE.replace('printf "%s" "$TEXT"', 'echo params.TEXT'),
    SOURCE.replace('printf "%s" "$TEXT"', 'echo "$GITHUB_ENV"'),
    SOURCE.replace("stages {", "parameters { string(name: 'OTHER', defaultValue: 'a') } stages {"),
    source("password(name: 'PASS', defaultValue: 'secret')"),
])
def test_opt_in_remains_blocked_for_unsupported_contracts(text):
    analysis = analyze_source(text, enable_parameters=True)
    assert not analysis.parameters_enabled and analysis.conversion_blocked
    assert generate_workflow(analysis) == generate_workflow(analyze_source(text))


def test_cli_opt_in(tmp_path, monkeypatch):
    from pipebridge.cli import main
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Jenkinsfile").write_text(SOURCE)
    assert main(["convert", "Jenkinsfile", "--enable-parameters", "--output", "migration"]) == 0
    workflow = yaml.safe_load((tmp_path / "migration/workflow.yml").read_text())
    assert workflow[True]["workflow_dispatch"]["inputs"]["FLAG"]["default"] is False


def test_guard_rejects_malformed_context():
    workflow, _ = generated()
    guard = workflow["jobs"]["migrated-pipeline"]["steps"][0]
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", guard["run"]],
        env={**os.environ, "PIPEBRIDGE_EVENT": "workflow_dispatch",
             "PIPEBRIDGE_INPUTS_JSON": "{", "PIPEBRIDGE_EVENT_INPUTS_JSON": "{}"},
        text=True, capture_output=True)
    assert result.returncode != 0
    assert result.stderr == "Invalid workflow dispatch inputs\n"


def test_hosted_empty_default_omitted_in_both_contexts():
    # GitHub dispatch logs show that explicit empty string and omitted empty
    # default both produce this exact context shape.
    outcome = guard_run(dict(FLAG=False, MODE="3.10"), dict(FLAG="false", MODE="3.10"))
    assert outcome.returncode == 0, outcome.stderr


def test_missing_boolean_is_not_an_empty_default():
    outcome = guard_run(dict(TEXT="", MODE="3.10"), dict(TEXT="", MODE="3.10"))
    assert outcome.returncode != 0


def test_missing_nonempty_string_default_remains_blocked():
    workflow, _ = generated(SOURCE.replace("defaultValue: ''", "defaultValue: 'required-value'"))
    guard = workflow["jobs"]["migrated-pipeline"]["steps"][0]
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", guard["run"]],
        env={**os.environ, "PIPEBRIDGE_EVENT": "workflow_dispatch",
             "PIPEBRIDGE_INPUTS_JSON": '{"FLAG":false,"MODE":"3.10"}',
             "PIPEBRIDGE_EVENT_INPUTS_JSON": '{"FLAG":"false","MODE":"3.10"}'},
        text=True, capture_output=True)
    assert result.returncode != 0
    assert result.stderr == "Invalid workflow dispatch inputs\n"


def test_report_warns_about_gitHub_blank_nonempty_default_normalization():
    from pipebridge.reporting import render_markdown_report
    _, result = generated(SOURCE.replace("defaultValue: ''", "defaultValue: 'nonempty'"))
    report = build_report(result, "Jenkinsfile", None)
    warning = report["parameters"]["dispatch_limitation"]
    assert "explicitly blank" in warning and "non-empty defaults" in warning
    assert warning in render_markdown_report(report)
    _, empty_result = generated()
    assert "dispatch_limitation" not in build_report(empty_result, "Jenkinsfile", None)["parameters"]
