"""Provenance and isolation checks for the actual hosted dispatch fixture."""
from pathlib import Path
import runpy

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_live_workflow_is_exact_cli_output():
    script = runpy.run_path(str(ROOT / "scripts/generate-parameter-live.py"))
    actual = (ROOT / ".github/workflows/parameter-generated-live.yml").read_text()
    assert actual == script["generate"]()
    workflow = yaml.safe_load(actual)
    assert set(workflow[True]) == {"workflow_dispatch"}
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert inputs["FLAG"]["default"] is False
    assert inputs["TEXT"]["default"] == ""
    assert inputs["MODE"]["options"] == ["3.10", "true"]
    job = workflow["jobs"]["migrated-pipeline"]
    assert "env" not in job
    guard, checkout, *consumers = job["steps"]
    assert guard["name"] == "Validate workflow dispatch parameters"
    assert "env" not in checkout
    assert all(set(step["env"]) == set(inputs) for step in consumers)
    assert all("if" not in step and "continue-on-error" not in step for step in job["steps"])
    assert all("${{" not in step.get("run", "") for step in job["steps"])
