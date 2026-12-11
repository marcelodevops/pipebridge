"""A provenance test for the disposable hosted fixture; never accesses secrets."""
from pathlib import Path
import runpy

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_checked_in_live_workflow_matches_actual_cli_generation():
    script = runpy.run_path(str(ROOT / "scripts/generate-username-password-live.py"))
    actual = (ROOT / ".github/workflows/username-password-generated-live.yml").read_text()
    assert actual == script["generate"]()
    jobs = yaml.safe_load(actual)["jobs"]
    assert set(jobs) == {"positive", "missing-username", "missing-password"}
    positive = jobs["positive"]
    assert "env" not in positive and "continue-on-error" not in positive
    for case, job in jobs.items():
        assert len(job["steps"]) == 6
        for index, step in enumerate(job["steps"]):
            assert "continue-on-error" not in step
            assert "if" not in step
            assert ("env" in step) == (index in (2, 3, 4))
            assert "secrets." not in step.get("run", "")
        assert job["steps"][2]["name"] == "Verify required username/password credentials"
        assert [s.get("run") for s in job["steps"]] == [s.get("run") for s in positive["steps"]]
        for index in (2, 3, 4):
            env = job["steps"][index]["env"]
            assert env["LOGIN_USER"] == ("${{ secrets.PBTEST_PAIR_91638F5_ABSENT_USER }}"
                                         if case == "missing-username" else positive["steps"][index]["env"]["LOGIN_USER"])
            assert env["LOGIN_PASSWORD"] == ("${{ secrets.PBTEST_PAIR_91638F5_ABSENT_PASSWORD }}"
                                             if case == "missing-password" else positive["steps"][index]["env"]["LOGIN_PASSWORD"])
