import json

import pytest
import yaml

from pipebridge.cli import main


@pytest.mark.parametrize(("directives", "issues"), [
    ("input { message 'PRIVATE_MESSAGE'; id 'deploy'; ok 'PRIVATE_BUTTON' }", [None]),
    ("input { message \"$DYNAMIC\" }", ["input field requires a nonempty literal string"]),
    ("input { message 'PRIVATE_MESSAGE'; submitter 'PRIVATE_REVIEWER' }", ["unsupported input directive"]),
    ("input { message 'PRIVATE_MESSAGE' }; when { environment name: 'RUN', value: 'yes' }",
     ["input requires a standalone sequential stage without when"]),
    ("input { message 'one' }; input { message 'two' }",
     ["duplicate input directive", "duplicate input directive"]),
])
def test_stage_input_inventory_is_review_only(tmp_path, directives, issues):
    source = tmp_path / "Jenkinsfile"
    source.write_text(f"""
pipeline {{
    agent any
    stages {{
        stage('Deploy') {{
            {directives}
            steps {{ sh 'PRIVATE_BODY' }}
        }}
    }}
}}
""")
    output = tmp_path / "out"
    assert main(["convert", str(source), "--output", str(output)]) == 2
    report_text = (output / "migration-report.json").read_text()
    approvals = json.loads(report_text)["input_approvals"]
    assert [approval["issue"] for approval in approvals] == issues
    assert all(approval["stage"] == "Deploy" and approval["stage_line"] == 5
               and approval["source_line"] == 6 for approval in approvals)
    workflow = (output / "workflow.yml").read_text()
    markdown = (output / "migration-report.md").read_text()
    assert "PB-INPUT" in report_text
    assert "Input approvals (review only)" in markdown
    assert all(job["if"] is False for job in yaml.safe_load(workflow)["jobs"].values())
    assert "PRIVATE_" not in (report_text + markdown + workflow)
