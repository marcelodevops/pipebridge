"""Opt-in only; preserve the default blocked artifact contract."""
import json
from pathlib import Path

import pytest
import yaml

from pipebridge.cli import main
from tests.test_tools_cli import SOURCE, prepare


@pytest.mark.parametrize('command', ['analyze', 'convert'])
def test_explicit_opt_in_requires_exact_mapping(tmp_path, monkeypatch, capsys, command):
    prepare(tmp_path, monkeypatch)
    args = [command, 'Jenkinsfile', '--tool-map', 'tools.json', '--enable-tools']
    args += ['--format', 'json'] if command == 'analyze' else ['--output', 'out']
    assert main(args) == 0
    output = capsys.readouterr().out
    report = json.loads(output) if command == 'analyze' else json.loads(Path('out/migration-report.json').read_text())
    assert report['tools']['conversion_enabled'] is True
    assert report['tools']['runtime_verification'] == 'not_performed'
    assert 'PB-TOOLS' not in report['blockers']
    if command == 'convert':
        job = yaml.safe_load(Path('out/workflow.yml').read_text())['jobs']['migrated-pipeline']
        assert 'if' not in job
        assert job['steps'][0]['name'] == 'Checkout source (implicit)'
        assert job['steps'][2]['with']['verify-signature'] == 'true'
        assert job['steps'][3]['name'] == 'Verify selected Temurin JDK'
        assert Path('out/scripts/pipebridge_tools.py').is_file()


@pytest.mark.parametrize('source', [
    SOURCE.replace("Corporate Java", "Other"),
    SOURCE.replace("jdk 'Corporate Java'", "maven 'Corporate Java'"),
    SOURCE.replace("agent any", "agent { label 'builder' }"),
    SOURCE.replace("steps {", "environment { JAVA_TOOL_OPTIONS = 'bad' }; steps {"),
    SOURCE.replace("steps {", "when { branch 'main' }; steps {"),
    SOURCE.replace("checkout scm;", "script { echo 'unsupported' };"),
    SOURCE.replace("stages {", "parameters { string(name: 'X') }; stages {"),
    SOURCE.replace("tools { jdk 'Corporate Java' };", "tools { jdk 'Corporate Java'; jdk 'Corporate Java' };"),
])
def test_opt_in_never_clears_unsupported_or_other_blockers(tmp_path, monkeypatch, capsys, source):
    prepare(tmp_path, monkeypatch, source)
    assert main(['convert', 'Jenkinsfile', '--tool-map', 'tools.json', '--enable-tools', '--output', 'out']) == 2
    capsys.readouterr()
    report = json.loads(Path('out/migration-report.json').read_text())
    assert not report['tools']['conversion_enabled']
    assert 'PB-TOOLS' in report['blockers']
    assert all(j['if'] is False for j in yaml.safe_load(Path('out/workflow.yml').read_text())['jobs'].values())


def test_opt_in_without_mapping_stays_blocked(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(['convert', 'Jenkinsfile', '--enable-tools', '--output', 'out']) == 2
    assert not Path('out/scripts/pipebridge_tools.py').exists()


def test_opt_in_unused_map_does_not_change_no_tools_output(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch, SOURCE.replace("tools { jdk 'Corporate Java' };", ""))
    assert main(['convert', 'Jenkinsfile', '--output', 'out']) == 0
    capsys.readouterr()
    before = Path('out/workflow.yml').read_bytes()
    assert main(['convert', 'Jenkinsfile', '--output', 'out', '--tool-map', 'tools.json', '--enable-tools', '--force']) == 0
    assert Path('out/workflow.yml').read_bytes() == before


def test_live_jobs_match_unmodified_generated_output():
    from pipebridge.analysis import analyze_source
    from pipebridge.toolmap import load_tool_map
    from pipebridge.workflow import generate_workflow
    from pipebridge.tooladapter import adapter_scripts
    base = Path('docs/tools-translation')
    cases = {
        'jdk21-postlude': (base/'fixtures/positive/postlude-helper.Jenkinsfile', base/'maps/jdk.json'),
        'jdk17': (base/'fixtures/positive/pipeline-jdk.Jenkinsfile', Path('examples/tools-live/jdk17/tool-map.json')),
        'unavailable': (base/'fixtures/positive/pipeline-jdk.Jenkinsfile', base/'maps/unavailable-version.json'),
    }
    live = yaml.safe_load(Path('.github/workflows/tools-slice6-live.yml').read_text())
    assert set(live['jobs']) == set(cases)
    for name, (source, mapping) in cases.items():
        dest = Path('examples/tools-opt-in')/name
        analysis = analyze_source(source.read_text(), source_path=str(source), tool_map=load_tool_map(mapping), enable_tools=True)
        assert analysis.tools_enabled and not analysis.conversion_blocked
        workflow = generate_workflow(analysis, source_name=source.name, output_dir=dest)
        assert workflow == (dest/'workflow.yml').read_text()
        generated = yaml.safe_load(workflow)
        assert live['jobs'][name] == generated['jobs']['migrated-pipeline']
        for path, contents in adapter_scripts(analysis.tool_resolution).items():
            assert (dest/path).read_text() == contents
