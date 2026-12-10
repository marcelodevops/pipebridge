"""Explicit stage opt-in, exact source ownership, generated runtime artifacts."""
import json
from pathlib import Path

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.toolmap import load_tool_map
from pipebridge.workflow import generate_workflow
from pipebridge.stageadapter import stage_scripts

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'examples/tools-stage-opt-in/Jenkinsfile'
MAP = ROOT / 'examples/tools-stage-opt-in/tool-map.json'


@pytest.mark.parametrize('flags,expected', [
    ([], 2), (['--enable-tools'], 2), (['--enable-stage-tools'], 2),
    (['--enable-tools','--enable-stage-tools'], 0),
])
def test_stage_requires_both_flags(tmp_path, monkeypatch, flags, expected):
    monkeypatch.chdir(tmp_path)
    assert main(['convert', str(FIXTURE), '--tool-map', str(MAP), '--output', 'out', *flags]) == expected
    job = yaml.safe_load(Path('out/workflow.yml').read_text())['jobs']['migrated-pipeline']
    if expected:
        assert job['if'] is False
        assert not Path('out/scripts/pipebridge_stage_tools.py').exists()
    else:
        assert 'if' not in job
        setups = [s for s in job['steps'] if s.get('uses','').startswith('actions/setup-java@')]
        assert [s['with']['set-default'] for s in setups] == ['true','false']
        assert all(s['with']['verify-signature'] == 'true' for s in setups)
        assert setups[0]['with']['settings-path'] != setups[1]['with']['settings-path']
        consumers = [s for s in job['steps'] if 'PIPEBRIDGE_STAGE_SCRIPT' in s.get('env',{})]
        assert ['selected' if ' selected ' in s['run'] else 'baseline' for s in consumers] == ['baseline']*2+['selected']*2+['baseline']*2
        assert 'PB_SCOPE_EXPECTED' not in consumers[-1]['env']


@pytest.mark.parametrize('transform', [
    lambda s:s.replace("jdk 'Stage JDK'","jdk 'Missing'"),
    lambda s:s.replace("stage('After') {","stage('After') { tools { jdk 'Stage JDK' };"),
    lambda s:s.replace("sh 'javac -version'","checkout scm"),
    lambda s:s.replace("sh 'javac -version'","sh 'echo x >> $GITHUB_PATH'"),
    lambda s:s.replace("stage('Override') {","stage('Override') { when { branch 'main' };"),
    lambda s:s.replace("stage('Override') {","stage('Override') { environment { PB_SCOPE_HOME = 'bad' };"),
    lambda s:s.replace("sh 'javac -version'","script { echo 'unsupported' }"),
])
def test_unsupported_stage_combinations_still_blocked(transform):
    a=analyze_source(transform(FIXTURE.read_text()),tool_map=load_tool_map(MAP),enable_tools=True,enable_stage_tools=True)
    assert a.conversion_blocked and not a.tools_enabled
    assert any(f.code=='PB-TOOLS' for f in a.findings if f.is_blocker)


def test_live_jobs_and_scripts_match_converter():
    root=Path('examples/tools-stage-opt-in')
    live=yaml.safe_load(Path('.github/workflows/tools-stage-opt-in-live.yml').read_text())
    for name,source,mapping,dest in [
        ('override',root/'Jenkinsfile',root/'tool-map.json',root/'migration'),
        ('stage-only',root/'stage-only/Jenkinsfile',root/'tool-map.json',root/'stage-only/migration'),
        ('unavailable',root/'Jenkinsfile',root/'unavailable/tool-map.json',root/'unavailable/migration'),
    ]:
        a=analyze_source(source.read_text(),source_path=str(source),tool_map=load_tool_map(mapping),enable_tools=True,enable_stage_tools=True)
        assert a.tools_enabled and not a.conversion_blocked
        rendered=generate_workflow(a,source_name=source.name,output_dir=dest)
        assert rendered==(dest/'workflow.yml').read_text()
        assert live['jobs'][name]==yaml.safe_load(rendered)['jobs']['migrated-pipeline']
        for path,contents in stage_scripts(a).items():
            assert (dest/path).read_text()==contents


def test_emitted_launcher_fails_closed_on_default_environment_drift(tmp_path):
    import os
    import subprocess
    import sys
    from pipebridge.stageadapter import LAUNCHER
    launcher=tmp_path/'launcher.py'
    launcher.write_text(LAUNCHER)
    script=tmp_path/'step.sh'
    script.write_text('touch marker')
    env=dict(os.environ,RUNNER_TEMP=str(tmp_path),PATH='/usr/bin:/bin',JAVA_HOME='/baseline')
    subprocess.run([sys.executable,str(launcher),'snapshot'],env=env,check=True)
    child=subprocess.run([sys.executable,str(launcher),'baseline','--',str(script)],cwd=tmp_path,env=dict(env,PATH='/changed'))
    assert child.returncode==1 and not (tmp_path/'marker').exists()
