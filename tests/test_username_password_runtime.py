"""Generated runtime opt-in: synthetic credentials only."""
import json
import os
import subprocess

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.credentials import CredentialMap, MappedUsernamePassword
from pipebridge.reporting import build_report
from pipebridge.workflow import generate_workflow

SOURCE = """pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'test -z "${LOGIN_USER:-}" && test -z "${LOGIN_PASSWORD:-}"'
                withCredentials([usernamePassword(credentialsId: 'pair', usernameVariable: 'LOGIN_USER', passwordVariable: 'LOGIN_PASSWORD')]) {
                    sh 'test -n "$LOGIN_USER"'
                    sh 'test -n "$LOGIN_PASSWORD"'
                }
                sh 'test -z "${LOGIN_USER:-}" && test -z "${LOGIN_PASSWORD:-}"'
            }
        }
    }
}
"""
MAP = CredentialMap({"pair": MappedUsernamePassword("USERNAME_SECRET", "PASSWORD_SECRET")}, 2)


def analyze(source=SOURCE, **options):
    return analyze_source(source, MAP, **{"secrets_ready": True, "enable_username_password": True, **options})


def steps(result):
    return yaml.safe_load(generate_workflow(result))["jobs"]["migrated-pipeline"]["steps"]


def test_scoped_pair_preflight_and_report():
    result = analyze()
    assert not result.conversion_blocked
    job = yaml.safe_load(generate_workflow(result))["jobs"]["migrated-pipeline"]
    assert "env" not in job and "if" not in job
    actual = job["steps"]
    assert len(actual) == 6
    assert actual[2]["name"] == "Verify required username/password credentials"
    env = {"LOGIN_USER": "${{ secrets.USERNAME_SECRET }}", "LOGIN_PASSWORD": "${{ secrets.PASSWORD_SECRET }}"}
    assert [s.get("env") for s in actual] == [None, None, env, env, env, None]
    assert all("secrets." not in s.get("run", "") for s in actual)
    report = build_report(result, "Jenkinsfile", None)
    assert report["credentials"]["required_secrets"] == ["PASSWORD_SECRET", "USERNAME_SECRET"]
    assert report["credentials"]["bindings"][0]["runtime_verification"] == "not_performed"


@pytest.mark.parametrize("username,password,success", [
    ("synthetic user", "synthetic ' password $", True),
    ("", "synthetic", False), ("synthetic", "", False), ("", "", False),
])
def test_actual_generated_preflight(username, password, success):
    generated = steps(analyze())[2]["run"]
    env = {**os.environ, "LOGIN_USER": username, "LOGIN_PASSWORD": password}
    proc = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", generated],
                          env=env, text=True, capture_output=True)
    assert (proc.returncode == 0) == success
    assert proc.stdout == ""
    assert proc.stderr == ("" if success else "Required credential is missing\n")


@pytest.mark.parametrize("options", [
    {"secrets_ready": False}, {"enable_username_password": False},
])
def test_missing_opt_in_stays_blocked(options):
    result = analyze(**options)
    assert result.conversion_blocked
    assert "secrets.USERNAME_SECRET" not in generate_workflow(result)


@pytest.mark.parametrize("source", [
    SOURCE.replace("LOGIN_USER", "PATH"),
    SOURCE.replace("LOGIN_PASSWORD", "BASH_ENV"),
    SOURCE.replace("LOGIN_PASSWORD", "login_user"),
    SOURCE.replace("agent any", "agent any\n environment { login_user = 'collision' }"),
    SOURCE.replace("agent any", "agent any\n environment { BASH_ENV = '/tmp/unsafe' }"),
    SOURCE.replace("stage('Build') {", "stage('Build') { when { branch 'main' }"),
    SOURCE.replace("sh 'test -n \"$LOGIN_USER\"'", "checkout scm"),
    SOURCE.replace("sh 'test -n \"$LOGIN_USER\"'", 'sh "echo literal"'),
    SOURCE.replace("agent any", "agent { label 'custom' }"),
    SOURCE.replace("sh 'test -n \"$LOGIN_USER\"'", "script { println 'opaque' }"),
    SOURCE.replace("sh 'test -n \"$LOGIN_USER\"'", "withCredentials([string(credentialsId: 'another', variable: 'TOKEN')]) { sh 'echo nested' }"),
    SOURCE.replace("agent any", "agent any\n tools { jdk 'java' }"),
])
def test_outside_bounded_contract_never_emits_pair(source):
    result = analyze(source)
    assert result.conversion_blocked
    workflow = generate_workflow(result)
    assert "secrets.USERNAME_SECRET" not in workflow
    assert "secrets.PASSWORD_SECRET" not in workflow
    assert all(job["if"] is False for job in yaml.safe_load(workflow)["jobs"].values())


def test_cli_explicit_opt_in(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Jenkinsfile").write_text(SOURCE)
    (tmp_path / "map.json").write_text(json.dumps({"schema_version": 2, "credentials": {
        "pair": {"type": "usernamePassword", "username_secret": "USERNAME_SECRET", "password_secret": "PASSWORD_SECRET"}}}))
    assert main(["convert", "Jenkinsfile", "--credential-map", "map.json",
                 "--secrets-ready", "--enable-username-password", "--output", "migration"]) == 0
    assert "Verify required username/password credentials" in (tmp_path / "migration/workflow.yml").read_text()


@pytest.mark.parametrize("variable", ["SHELLOPTS", "GCONV_PATH", "LD_PRELOAD", "PYTHONPATH", "GITHUB_ENV", "LC_ALL"])
def test_reserved_runtime_variables(variable):
    result = analyze(SOURCE.replace("LOGIN_USER", variable))
    assert result.conversion_blocked
    assert "secrets.USERNAME_SECRET" not in generate_workflow(result)


def test_explicit_environment_mutation_is_blocked():
    result = analyze(SOURCE.replace("test -n \"$LOGIN_USER\"", "echo x >> $GITHUB_ENV"))
    assert result.conversion_blocked


def test_pair_missing_mapping_is_blocked():
    result = analyze_source(SOURCE, CredentialMap({}, 2), secrets_ready=True,
                            enable_username_password=True)
    assert result.conversion_blocked


def test_generated_steps_scope_and_failure_execution():
    actual = steps(analyze())
    for missing in (None, "LOGIN_USER", "LOGIN_PASSWORD"):
        executed = []
        for step in actual[1:]:
            env = {k: v for k, v in os.environ.items() if k not in ("LOGIN_USER", "LOGIN_PASSWORD")}
            for key in step.get("env", {}):
                env[key] = "" if key == missing else "synthetic value"
            proc = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
                                  env=env, capture_output=True, text=True)
            executed.append(step["name"])
            if proc.returncode:
                assert missing is not None
                break
        assert len(executed) == (5 if missing is None else 2)


@pytest.mark.parametrize("source", [
    SOURCE.replace("stage('Build') {", "stage('Build') { when { environment name: 'X', value: 'Y' }"),
    SOURCE.replace("stage('Build') {", "stage('Build') { environment { LOGIN_PASSWORD = 'not-a-secret' }"),
    SOURCE.replace("stage('Build') {", "stage('Fanout') { parallel { stage('Build') {").replace(
        "        }\n    }\n}", "        } } }\n    }\n}"),
])
def test_composite_boundaries(source):
    result = analyze(source)
    assert result.conversion_blocked
    assert "secrets.USERNAME_SECRET" not in generate_workflow(result)
