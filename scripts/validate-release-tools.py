#!/usr/bin/env python3
"""Smoke-test an installed CLI outside the checkout; never run generated workflows."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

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
    print(f"Installed CLI {version}: Maven/Gradle disabled and enabled, and when smoke passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pipebridge", required=True, type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    validate(str(args.pipebridge.absolute()), args.version)
