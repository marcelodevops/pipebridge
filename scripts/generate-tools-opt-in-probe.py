"""Generate disposable hosted probe jobs from the actual CLI output, not copies of adapter steps."""
from pathlib import Path
import sys
import yaml
from pipebridge.cli import main

BASE = Path("docs/tools-translation")
OUT = Path("examples/tools-opt-in")
CASES = {
    "jdk21-postlude": (BASE / "fixtures/positive/postlude-helper.Jenkinsfile", BASE / "maps/jdk.json"),
    "jdk17": (BASE / "fixtures/positive/pipeline-jdk.Jenkinsfile", Path("examples/tools-live/jdk17/tool-map.json")),
    "unavailable": (BASE / "fixtures/positive/pipeline-jdk.Jenkinsfile", BASE / "maps/unavailable-version.json"),
}


def generate():
    jobs = {}
    for name, (source, mapping) in CASES.items():
        dest = OUT / name
        assert main(["convert", str(source), "--tool-map", str(mapping), "--enable-tools",
                     "--output", str(dest), "--force"]) == 0, name
        generated = yaml.safe_load((dest / "workflow.yml").read_text())
        assert generated["permissions"] == {"contents": "read"}
        assert generated["defaults"] == {"run": {"shell": "bash"}}
        job = generated["jobs"]["migrated-pipeline"]
        assert "if" not in job
        jobs[name] = job
    return {
        "name": "Tools Slice 6 - generated opt-in runtime",
        "on": {"workflow_dispatch": {}, "push": {"branches": ["feat/tools-slice-6-opt-in"]}},
        "permissions": {"contents": "read"},
        "defaults": {"run": {"shell": "bash"}},
        "jobs": jobs,
    }


if __name__ == "__main__":
    workflow = generate()
    Path(".github/workflows/tools-slice6-live.yml").write_text(
        "# Generated from actual opt-in CLI output; only job names and trigger differ.\n"
        + yaml.safe_dump(workflow, sort_keys=False, width=1000)
    )
