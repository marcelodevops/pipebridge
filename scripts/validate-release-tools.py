#!/usr/bin/env python3
"""Smoke-test an installed CLI outside the checkout; never run generated workflows."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[1]


def run(cli, cwd, args, expected=0):
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    result = subprocess.run([cli, *args], cwd=cwd, env=env,
                            text=True, capture_output=True, timeout=60)
    if result.returncode != expected:
        raise RuntimeError(f"{args}: expected {expected}, got {result.returncode}\n"
                           f"{result.stdout}\n{result.stderr}")
    return result.stdout


def validate(cli, version):
    with tempfile.TemporaryDirectory(prefix="pipebridge-release-smoke-") as temp:
        root = Path(temp)
        assert run(cli, root, ["--version"]).strip() == f"pipebridge {version}"
        for tool in ("maven", "gradle"):
            project = root / tool
            project.mkdir()
            example = ROOT / "examples" / f"tools-{tool}-opt-in"
            for name in ("Jenkinsfile", "tools.json"):
                shutil.copyfile(example / name, project / name)
            base = ["convert", "Jenkinsfile", "--tool-map", "tools.json"]
            run(cli, project, [*base, "--output", "blocked"], 2)
            assert "if: false" in (project / "blocked/workflow.yml").read_text()
            assert not (project / "blocked/scripts").exists()
            run(cli, project, [*base, "--enable-tools", f"--enable-{tool}-tools",
                               "--output", "enabled"])
            out = project / "enabled"
            report = json.loads((out / "migration-report.json").read_text())
            assert report["tool"]["version"] == version
            assert report["tools"][f"{tool}_adapter"]["runtime_verification"] == "not_performed"
            for name in ("pipebridge_tools.py", f"pipebridge_{tool}.py"):
                script = out / "scripts" / name
                assert script.is_file()
                assert script.read_bytes() == (example / "migration/scripts" / name).read_bytes()
            assert "if: false" not in (out / "workflow.yml").read_text()
        project = root / "when"
        project.mkdir()
        (project / "Jenkinsfile").write_text("""pipeline {
    agent any
    environment { TARGET = 'pipeline' }
    stages {
        stage('Build') {
            when { environment name: 'TARGET', value: 'pipeline' }
            environment { TARGET = 'stage' }
            steps { sh 'echo "$TARGET"' }
        }
    }
}
""")
        run(cli, project, ["convert", "Jenkinsfile", "--output", "migration"])
        out = project / "migration"
        assert (out / "scripts/pipebridge_when.py").is_file()
        assert "Evaluate when (Build)" in (out / "workflow.yml").read_text()
        assert "if: false" not in (out / "workflow.yml").read_text()
        project = root / "post"
        project.mkdir()
        example = ROOT / "examples/parallel-matrix/success"
        shutil.copyfile(example / "matrix-post.Jenkinsfile", project / "Jenkinsfile")
        shutil.copyfile(example / "matrix-post.workspace-contract.json", project / "workspace.json")
        base = ["convert", "Jenkinsfile", "--workspace-contract", "workspace.json"]
        run(cli, project, [*base, "--output", "blocked"], 2)
        blocked = (project / "blocked/workflow.yml").read_text()
        assert "if: false" in blocked and "pipebridge-finalizer:" not in blocked
        run(cli, project, [*base, "--enable-stage-post", "--enable-pipeline-post",
                           "--output", "enabled"])
        workflow = project / "enabled/workflow.yml"
        text = workflow.read_text()
        assert "if: false" not in text
        assert "Build cell post cleanup" in text
        assert "pipebridge-finalizer:" in text
        assert "def aggregate_graph_outcome(" in text and "def stage_file(" in text
        assert "retention-days: 1" in text
        if shutil.which("actionlint"):
            subprocess.run(["actionlint", str(workflow)], cwd=project, check=True, timeout=60)
        project = root / "approval"
        shutil.copytree(ROOT / "examples/approval-evidence", project)
        base = [
            "inspect-approval-environment", "environment.json",
            "--repository", "example-org/example-app", "--environment", "production",
            "--reviewer", "User:101", "--reviewer", "Team:202",
            "--jenkinsfile", "Jenkinsfile", "--input-line", "5",
            "--branch-policies", "branches.json",
        ]
        evidence = json.loads(run(cli, project, [*base, "--branch", "main"]))
        assert evidence["source_approval"]["status"] == "parameterless_input_identified"
        assert evidence["reviewer_identity_match"] == "exact_match_in_snapshot"
        assert evidence["deployment_branch"]["policy"] == "exact_match_in_snapshots"
        assert evidence["workflow_enablement"] is False
        mismatch = json.loads(run(cli, project, [*base, "--branch", "develop"], 2))
        assert mismatch["deployment_branch"]["policy"] == "unconfirmed"
        run(cli, project, ["convert", "Jenkinsfile", "--output", "blocked"], 2)
        assert "if: false" in (project / "blocked/workflow.yml").read_text()

        # Synthetic valid snapshot for --emit-approval-workflow smoke
        emitted_dir = root / "approval-emit"
        emitted_dir.mkdir()
        jenkinsfile = emitted_dir / "Jenkinsfile"
        shutil.copyfile(ROOT / "examples/approval-evidence/Jenkinsfile", jenkinsfile)
        shutil.copyfile(ROOT / "examples/approval-evidence/branches.json", emitted_dir / "branches.json")
        (emitted_dir / "environment.json").write_text(json.dumps({
            "id": 456,
            "name": "production",
            "url": "https://api.github.com/repos/example-org/example-app/environments/production",
            "can_admins_bypass": False,
            "protection_rules": [
                {
                    "type": "required_reviewers",
                    "prevent_self_review": True,
                    "reviewers": [{"type": "User", "reviewer": {"id": 101}}],
                },
                {"type": "branch_policy"},
            ],
            "deployment_branch_policy": {
                "protected_branches": False,
                "custom_branch_policies": True,
            },
        }))
        source_sha = hashlib.sha256(jenkinsfile.read_bytes()).hexdigest()
        emit_base = [
            "inspect-approval-environment", "environment.json",
            "--repository", "example-org/example-app", "--environment", "production",
            "--environment-id", "456",
            "--require-no-admin-bypass",
            "--reviewer", "User:101",
            "--jenkinsfile", "Jenkinsfile", "--input-line", "5",
            "--source-sha256", source_sha,
            "--branch-policies", "branches.json",
            "--emit-approval-workflow",
        ]
        workflow_text = run(cli, emitted_dir, [*emit_base, "--branch", "main"])
        workflow = yaml.safe_load(workflow_text)
        assert workflow["permissions"] == {"actions": "read"}
        on_cfg = workflow.get("on") if "on" in workflow else workflow.get(True)
        assert isinstance(on_cfg, dict) and list(on_cfg.keys()) == ["workflow_dispatch"]
        assert list(workflow["jobs"].keys()) == ["prepare", "gated"]
        prepare = workflow["jobs"]["prepare"]
        assert prepare["if"] == "github.repository == 'example-org/example-app' && github.ref == 'refs/heads/main'"
        gated = workflow["jobs"]["gated"]
        assert gated["needs"] == "prepare"
        assert gated["environment"] == "production"
        assert [step["name"] for step in gated["steps"]] == [
            "Recheck environment settings after approval",
            "Verify approval for this run",
            "Run migrated echo",
        ]
        assert "$GITHUB_RUN_ATTEMPT" in gated["steps"][1]["run"]
        assert "[101]" in gated["steps"][1]["run"]
        assert "Approved example" in gated["steps"][2]["run"]
        assert "actions/checkout" not in workflow_text
        assert "upload-artifact" not in workflow_text
        assert "download-artifact" not in workflow_text
        assert all("uses" not in step for job in (prepare, gated) for step in job["steps"])
        emitted_wf = emitted_dir / "approval-workflow.yml"
        emitted_wf.write_text(workflow_text)
        if shutil.which("actionlint"):
            subprocess.run(["actionlint", str(emitted_wf)], cwd=emitted_dir, check=True, timeout=60)

        # Negative cases: wrong source digest, mismatched policy, unsupported source
        wrong_sha = [
            *("0" * 64 if arg == source_sha else arg for arg in emit_base),
            "--branch", "main",
        ]
        assert "jobs:" not in run(cli, emitted_dir, wrong_sha, 1)
        assert "jobs:" not in run(cli, emitted_dir, [*emit_base, "--branch", "develop"], 2)
        bad_jf = emitted_dir / "BadJenkinsfile"
        bad_jf.write_text(jenkinsfile.read_text().replace("echo ", "sh "))
        bad_sha = hashlib.sha256(bad_jf.read_bytes()).hexdigest()
        bad_args = [
            "inspect-approval-environment", "environment.json",
            "--repository", "example-org/example-app", "--environment", "production",
            "--environment-id", "456",
            "--require-no-admin-bypass",
            "--reviewer", "User:101",
            "--jenkinsfile", "BadJenkinsfile", "--input-line", "5",
            "--source-sha256", bad_sha,
            "--branch-policies", "branches.json",
            "--emit-approval-workflow", "--branch", "main",
        ]
        assert "jobs:" not in run(cli, emitted_dir, bad_args, 1)

        # Preserve default PB-INPUT disabled
        run(cli, emitted_dir, ["convert", "Jenkinsfile", "--output", "blocked"], 2)
        assert "if: false" in (emitted_dir / "blocked/workflow.yml").read_text()
    print(f"Installed CLI {version}: tools, when, matrix post, approval evidence, and approval workflow smoke passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pipebridge", required=True, type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    validate(str(args.pipebridge.absolute()), args.version)
