"""Offline draft adapter checks; fake JDKs do not certify upstream downloads."""
import dataclasses
import importlib
import os
from pathlib import Path
import subprocess
import sys

import pytest

from pipebridge.analysis import analyze_source
from pipebridge.toolmap import load_tool_map
from pipebridge.toolresolver import resolve_tools


def adapter():
    return importlib.import_module('pipebridge.tooladapter')


@pytest.fixture
def resolution(tmp_path):
    data = Path('docs/tools-translation/maps/jdk.json').read_text()
    path = tmp_path / 'map.json'
    path.write_text(data)
    analysis = analyze_source("pipeline {\n agent any\n stages { stage('Build') { steps { echo 'ok' } } }\n tools { jdk 'Corporate Java' }\n }")
    result = resolve_tools(analysis, load_tool_map(path))
    assert result.static_eligible
    return result


def test_draft_steps_contract(resolution):
    steps = adapter().adapter_steps(resolution, '.pipebridge/scripts/pipebridge_tools.py')
    before, setup, after = steps
    assert before['run'] == 'python3 "$GITHUB_WORKSPACE/$PIPEBRIDGE_TOOL_SCRIPT" runner'
    assert before['env']['PIPEBRIDGE_TOOL_SCRIPT'] == '.pipebridge/scripts/pipebridge_tools.py'
    assert after['run'].endswith('" jdk')
    assert setup['uses'] == 'actions/setup-java@dd06d9cba3e5552c54d9f8ea23572deb30010f7c'
    assert setup['with'] == {
        'java-version': '21.0.5+11.0.LTS', 'distribution': 'temurin', 'java-package': 'jdk',
        'architecture': 'x64', 'check-latest': 'false', 'set-default': 'true',
        'force-download': 'true', 'verify-signature': 'true', 'cache-jdk': 'false',
        'overwrite-settings': 'false',
        'settings-path': '${{ runner.temp }}/pipebridge-tools-${{ github.job }}-${{ github.run_id }}-${{ github.run_attempt }}',
        'show-download-progress': 'true', 'problem-matcher': 'false',
    }
    assert after['env']['PIPEBRIDGE_JAVA_PATH'] == '${{ steps.pipebridge_setup_java.outputs.path }}'
    assert after['env']['PIPEBRIDGE_JAVA_VERSION'] == '${{ steps.pipebridge_setup_java.outputs.version }}'
    assert after['env']['PIPEBRIDGE_EXPECTED_JAVA'] == '21.0.5+11'
    assert all('continue-on-error' not in s for s in steps)
    assert resolution.conversion_enabled is False


def test_ineligible_emits_nothing(resolution):
    blocked = dataclasses.replace(resolution, entries=())
    assert adapter().adapter_steps(blocked, 'scripts/pipebridge_tools.py') == []
    assert adapter().adapter_scripts(blocked) == {}


@pytest.mark.parametrize('path', ['/tmp/x', '../scripts/pipebridge_tools.py', 'scripts/x.py', 'a/../scripts/pipebridge_tools.py'])
def test_script_path_is_code_owned(resolution, path):
    with pytest.raises(ValueError):
        adapter().adapter_steps(resolution, path)


@pytest.fixture
def verifier(tmp_path, resolution):
    script = tmp_path / 'verifier.py'
    scripts = adapter().adapter_scripts(resolution)
    assert set(scripts) == {'scripts/pipebridge_tools.py'}
    script.write_text(scripts['scripts/pipebridge_tools.py'])
    home = tmp_path / 'JDK with spaces'
    (home / 'bin').mkdir(parents=True)
    env = dict(os.environ, JAVA_HOME=str(home), PATH=str(home / 'bin') + os.pathsep + os.environ['PATH'],
               PIPEBRIDGE_JAVA_PATH=str(home), PIPEBRIDGE_JAVA_VERSION='21.0.5+11',
               PIPEBRIDGE_EXPECTED_JAVA='21.0.5+11')
    return script, home, env


def fake_jdk(home, runtime='21.0.5+11-LTS', vendor='Eclipse Adoptium', arch='amd64', javac='21.0.5', release='21.0.5', release_runtime='21.0.5+11-LTS', code=0):
    properties = f'    java.runtime.version = {runtime}\n    java.vendor = {vendor}\n    os.arch = {arch}\n    java.home = {home}\n'
    for name, output in [('java', properties), ('javac', f'javac {javac}\n')]:
        body = f'#!{sys.executable}\nimport sys\nassert sys.argv[1:] == {(["-XshowSettings:properties", "-version"] if name == "java" else ["-version"])!r}\nsys.stderr.write({output!r})\nsys.exit({code})\n'
        (home / 'bin' / name).write_text(body)
        (home / 'bin' / name).chmod(0o755)
    (home / 'release').write_text(f'JAVA_VERSION="{release}"\nJAVA_RUNTIME_VERSION="{release_runtime}"\n')


def run(verifier, mode='jdk'):
    script, _, env = verifier
    return subprocess.run([sys.executable, str(script), mode], env=env, capture_output=True, text=True)


@pytest.mark.parametrize('runtime,action', [('21.0.5+11', '21.0.5+11'), ('21.0.5+11-LTS', '21.0.5+11'), ('21.0.5+11-LTS', '21.0.5+11.0.LTS')])
def test_fake_jdk_success(verifier, runtime, action):
    _, home, env = verifier
    env['PIPEBRIDGE_JAVA_VERSION'] = action
    fake_jdk(home, runtime=runtime)
    result = run(verifier)
    assert result.returncode == 0, result.stderr
    assert '21.0.5+11' in result.stdout


@pytest.mark.parametrize('change', [
    {'runtime': '21.0.5+12'}, {'runtime': '21.0.5+11-other'},
    {'vendor': 'Oracle Corporation'}, {'arch': 'aarch64'}, {'javac': '21.0.6'},
    {'release': '21.0.6'}, {'release_runtime': '21.0.5+12'}, {'release_runtime': '21.0.5'}, {'code': 7},
])
def test_fake_jdk_mismatch_fails(verifier, change):
    fake_jdk(verifier[1], **change)
    assert run(verifier).returncode != 0


@pytest.mark.parametrize('key,value', [('PIPEBRIDGE_JAVA_VERSION', '21'), ('PIPEBRIDGE_JAVA_VERSION', '21.0.5+12'), ('PIPEBRIDGE_JAVA_VERSION', '21.0.5+12.0.LTS'), ('PIPEBRIDGE_JAVA_VERSION', '21.0.5+11.1.LTS'), ('PIPEBRIDGE_JAVA_VERSION', '21.0.5+11.0.LTS.extra'), ('PIPEBRIDGE_JAVA_VERSION', '21.0.5+11.0.lts'), ('PIPEBRIDGE_JAVA_VERSION', '21.0.5+11.0.LTS '), ('PIPEBRIDGE_JAVA_PATH', 'relative'), ('JAVA_HOME', '/missing')])
def test_output_and_home_mismatch(verifier, key, value):
    fake_jdk(verifier[1])
    verifier[2][key] = value
    assert run(verifier).returncode != 0


@pytest.mark.parametrize('name', ['java', 'javac'])
def test_escaped_executable_fails(verifier, tmp_path, name):
    fake_jdk(verifier[1])
    executable = verifier[1] / 'bin' / name
    outside = tmp_path / name
    executable.rename(outside)
    executable.symlink_to(outside)
    assert run(verifier).returncode != 0


def test_missing_release_fails(verifier):
    fake_jdk(verifier[1])
    (verifier[1] / 'release').unlink()
    assert run(verifier).returncode != 0


@pytest.mark.parametrize('system,machine,ok', [('Linux', 'x86_64', True), ('Darwin', 'x86_64', False), ('Linux', 'aarch64', False)])
def test_runner_runtime_contract(resolution, tmp_path, system, machine, ok):
    script = adapter().adapter_scripts(resolution)['scripts/pipebridge_tools.py']
    # Execute the emitted program, replacing only platform facts, never host probes.
    harness = f'import platform,sys\nplatform.system=lambda: {system!r}\nplatform.machine=lambda: {machine!r}\nsys.argv=["verifier", "runner"]\nexec({script!r})'
    result = subprocess.run([sys.executable, '-c', harness], capture_output=True, text=True)
    assert (result.returncode == 0) is ok


def test_release_lts_suffix_is_exactly_normalized(verifier):
    fake_jdk(verifier[1], release_runtime='21.0.5+11-LTS')
    assert run(verifier).returncode == 0


@pytest.mark.parametrize('release', ['21.0.5+11-other', '21.0.5+11-LTS-extra'])
def test_other_release_suffixes_fail(verifier, release):
    fake_jdk(verifier[1], release_runtime=release)
    assert run(verifier).returncode != 0


def test_compiler_process_failure(verifier):
    fake_jdk(verifier[1])
    (verifier[1] / 'bin' / 'javac').write_text(f'#!{sys.executable}\nimport sys\nsys.exit(9)\n')
    assert run(verifier).returncode != 0


@pytest.mark.parametrize('name', ['java', 'javac'])
def test_missing_executable(verifier, name):
    fake_jdk(verifier[1])
    (verifier[1] / 'bin' / name).unlink()
    assert run(verifier).returncode != 0


def test_runtime_home_mismatch(verifier):
    fake_jdk(verifier[1])
    java = verifier[1] / 'bin' / 'java'
    java.write_text(java.read_text().replace('java.home = ', 'unrecognized.home = '))
    assert run(verifier).returncode != 0


def test_generated_shell_transports_output_as_data(verifier, resolution, tmp_path):
    script, home, env = verifier
    workspace = tmp_path / 'workspace with spaces'
    target = workspace / 'draft/scripts/pipebridge_tools.py'
    target.parent.mkdir(parents=True)
    target.write_text(script.read_text())
    fake_jdk(home)
    env['GITHUB_WORKSPACE'] = str(workspace)
    env['PIPEBRIDGE_TOOL_SCRIPT'] = 'draft/scripts/pipebridge_tools.py'
    steps = adapter().adapter_steps(resolution, 'draft/scripts/pipebridge_tools.py')
    result = subprocess.run(['bash', '-e', '-c', steps[2]['run']], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    marker = tmp_path / 'injected'
    env['PIPEBRIDGE_JAVA_PATH'] = '$(touch ' + str(marker) + ')'
    result = subprocess.run(['bash', '-e', '-c', steps[2]['run']], env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert not marker.exists()


def test_canonical_home_alias_is_accepted(verifier, tmp_path):
    fake_jdk(verifier[1])
    alias = tmp_path / 'alias'
    alias.symlink_to(verifier[1], target_is_directory=True)
    verifier[2]['JAVA_HOME'] = str(alias)
    assert run(verifier).returncode == 0


def test_no_tools_emits_nothing():
    assert adapter().adapter_scripts(None) == {}
    assert adapter().adapter_steps(None, 'scripts/pipebridge_tools.py') == []


def test_output_directory_is_only_environment_data(resolution):
    path = 'draft ${{ inputs.untrusted }}/scripts/pipebridge_tools.py'
    steps = adapter().adapter_steps(resolution, path)
    for step in (steps[0], steps[2]):
        assert step['env']['PIPEBRIDGE_TOOL_SCRIPT'] == path
        assert path not in step['run']
        assert '${{' not in step['run']


def test_release_requires_runtime_build(verifier):
    fake_jdk(verifier[1])
    (verifier[1] / 'release').write_text('JAVA_VERSION="21.0.5"\n')
    assert run(verifier).returncode != 0


def test_jdk17_catalog_contract(tmp_path):
    path = tmp_path / 'map.json'
    path.write_text(Path('docs/tools-translation/maps/jdk.json').read_text().replace('21.0.5+11', '17.0.13+11'))
    analysis = analyze_source("pipeline { agent any; tools { jdk 'Corporate Java' }; stages { stage('Build') { steps { echo 'ok' } } } }")
    result = resolve_tools(analysis, load_tool_map(path))
    assert result.static_eligible
    steps = adapter().adapter_steps(result, 'scripts/pipebridge_tools.py')
    assert steps[1]['with']['java-version'] == '17.0.13+11'
    assert steps[2]['env']['PIPEBRIDGE_EXPECTED_JAVA'] == '17.0.13+11'


@pytest.mark.parametrize('action,ok', [('17.0.13+11', True), ('17.0.13+12', False), ('17.0.13+11.0.LTS', False)])
def test_jdk17_exact_action_output(verifier, action, ok):
    _, home, env = verifier
    env.update(PIPEBRIDGE_EXPECTED_JAVA='17.0.13+11', PIPEBRIDGE_JAVA_VERSION=action)
    fake_jdk(home, runtime='17.0.13+11', javac='17.0.13', release='17.0.13', release_runtime='17.0.13+11')
    assert (run(verifier).returncode == 0) is ok
