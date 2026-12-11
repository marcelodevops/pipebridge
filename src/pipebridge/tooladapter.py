"""Standalone disabled-draft adapter; never enables conversion or probes locally.

The parent owns checkout, workflow disabling, and placement before consumers.
The reviewed action's strict signature/download behavior remains an enablement
gate: fixed inputs and fake verifier tests are not upstream runtime evidence.
Only the exact -LTS suffix is normalized in runtime versions; the pinned
action uses the observed catalog spelling for each supported JDK family.
"""
from __future__ import annotations

from .toolresolver import ToolResolution

SCRIPT_PATH = 'scripts/pipebridge_tools.py'
SETUP_JAVA_PIN = 'dd06d9cba3e5552c54d9f8ea23572deb30010f7c'

# A self-contained Python 3 program, emitted verbatim, not executed by conversion.
VERIFIER_SCRIPT = r'''"""Fail closed before translated tool consumers; evidence stays in job logs."""
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def full_version(value):
    # The only accepted runtime normalization is the exact trailing LTS marker.
    return value[:-4] if value.endswith('-LTS') else value


def absolute_directory(value):
    require(bool(value) and not any(ord(c) < 32 or ord(c) == 127 for c in value),
            'invalid JDK directory')
    path = Path(value)
    require(path.is_absolute() and '..' not in path.parts, 'JDK directory must be absolute')
    path = path.resolve(strict=True)
    require(path.is_dir(), 'JDK directory is not a directory')
    return path


def properties(text):
    result = {}
    for line in text.splitlines():
        match = re.fullmatch(r'\s*([\w.]+)\s*=\s*(.*?)\s*', line)
        if match:
            key, value = match.groups()
            require(key not in result, 'duplicate Java property')
            result[key] = value
    return result


def probe(executable, arguments):
    completed = subprocess.run([str(executable), *arguments], check=True,
                               capture_output=True, text=True, timeout=15)
    return completed.stdout + '\n' + completed.stderr


def verify_jdk():
    expected = os.environ.get('PIPEBRIDGE_EXPECTED_JAVA', '')
    require(re.fullmatch(r'(?:17|21)\.0\.[0-9]{1,3}\+[0-9]{1,3}', expected),
            'invalid exact JDK request')
    # The pinned Temurin catalog appends .0.LTS to the exact build.
    # Accept only the canonical request or that literal representation.
    catalog = expected + '.0.LTS' if expected.startswith('21.') else expected
    require(os.environ.get('PIPEBRIDGE_JAVA_VERSION') in (expected, catalog),
            'setup-java version/build mismatch')
    home = absolute_directory(os.environ.get('PIPEBRIDGE_JAVA_PATH', ''))
    require(absolute_directory(os.environ.get('JAVA_HOME', '')) == home,
            'JAVA_HOME differs from setup-java output')
    executables = {}
    for name in ('java', 'javac'):
        found = shutil.which(name)
        require(found is not None, name + ' missing from PATH')
        actual = Path(found).resolve(strict=True)
        selected = (home / 'bin' / name).resolve(strict=True)
        require(actual == selected and actual.is_relative_to(home) and actual.is_file(),
                name + ' does not resolve inside selected JDK')
        executables[name] = actual
    props = properties(probe(executables['java'], ['-XshowSettings:properties', '-version']))
    require(full_version(props.get('java.runtime.version', '')) == expected,
            'Java runtime patch/build mismatch')
    require(props.get('java.vendor') == 'Eclipse Adoptium', 'Java vendor is not Temurin')
    require(props.get('os.arch') == 'amd64', 'Java architecture is not x64')
    require(absolute_directory(props.get('java.home', '')) == home, 'runtime java.home mismatch')
    compiler = probe(executables['javac'], ['-version']).strip()
    require(compiler == 'javac ' + expected.split('+')[0], 'javac patch mismatch')
    release = (home / 'release').read_text(encoding='utf-8')
    versions = re.findall(r'^JAVA_VERSION="([^"\r\n]+)"$', release, re.MULTILINE)
    require(versions == [expected.split('+')[0]], 'JDK release patch mismatch')
    # Require release runtime metadata to tie the compiler's JDK to the build.
    # JAVA_VERSION is only the patch; it cannot establish build identity.
    runtime_versions = re.findall(r'^JAVA_RUNTIME_VERSION="([^"\r\n]+)"$', release, re.MULTILINE)
    require(len(runtime_versions) == 1 and full_version(runtime_versions[0]) == expected,
            'JDK release runtime patch/build mismatch')
    print('Verified Temurin JDK ' + expected + ' amd64 at ' + str(home))


def main():
    require(len(sys.argv) == 2, 'expected runner or jdk mode')
    if sys.argv[1] == 'runner':
        require(platform.system() == 'Linux' and platform.machine() == 'x86_64',
                'runner must be Linux x64')
        print('Verified runner Linux x64')
    elif sys.argv[1] == 'jdk':
        verify_jdk()
    else:
        raise ValueError('expected runner or jdk mode')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print('Pipebridge tool verification failed: ' + str(exc), file=sys.stderr)
        sys.exit(1)
'''


def adapter_scripts(resolution: ToolResolution | None) -> dict[str, str]:
    """Return output-relative scripts for an eligible disabled draft only."""
    if resolution is None or not resolution.static_eligible:
        return {}
    scripts = {SCRIPT_PATH: VERIFIER_SCRIPT}
    if resolution.maven_scoped:
        from .mavenadapter import SCRIPT_PATH as MAVEN_PATH, script_source
        scripts[MAVEN_PATH] = script_source()
    if resolution.gradle_scoped:
        from .gradleadapter import SCRIPT_PATH as GRADLE_PATH, script_source
        scripts[GRADLE_PATH] = script_source()
    return scripts


def adapter_steps(resolution: ToolResolution | None, script_path: str) -> list[dict]:
    """Return runner/setup/JDK steps; parent prefixes the code-owned script path.

    ``script_path`` is workspace-relative, optionally prefixed by the parent's
    output directory. Parent must escape GitHub expressions in the returned
    PIPEBRIDGE_TOOL_SCRIPT env value before YAML emission. Shell code is constant.
    The path is never supplied by a tool map. This function does
    not clear blockers, emit checkout, or authorize runnable tool workflows.
    """
    if resolution is None or not resolution.static_eligible:
        return []
    if (not isinstance(script_path, str) or script_path.startswith('/')
            or '\\' in script_path
            or any(ord(c) < 32 or ord(c) == 127 for c in script_path)
            or any(part in ('', '.', '..') for part in script_path.split('/'))
            or not (script_path == SCRIPT_PATH or script_path.endswith('/' + SCRIPT_PATH))):
        raise ValueError('expected workspace-relative code-owned tool script path')
    requested = next((e.requested for e in resolution.entries if e.declaration.tool_type == "jdk"), None)
    if requested is None:
        return []
    command = 'python3 "$GITHUB_WORKSPACE/$PIPEBRIDGE_TOOL_SCRIPT"'
    steps = [
        {'name': 'Verify tool runner contract', 'shell': 'bash', 'run': command + ' runner',
         'env': {'PIPEBRIDGE_TOOL_SCRIPT': script_path}},
        {
            'name': 'Set up Temurin JDK (v6.0.0)',
            'id': 'pipebridge_setup_java',
            'uses': 'actions/setup-java@' + SETUP_JAVA_PIN,
            'with': {
                'java-version': (requested.version + '.0.LTS'
                                 if requested.version.startswith('21.') else requested.version),
                'distribution': requested.distribution,
                'java-package': requested.package,
                'architecture': requested.architecture,
                'check-latest': 'false', 'set-default': 'true',
                'force-download': 'true', 'verify-signature': 'true',
                'cache-jdk': 'false', 'overwrite-settings': 'false',
                'settings-path': '${{ runner.temp }}/pipebridge-tools-${{ github.job }}-${{ github.run_id }}-${{ github.run_attempt }}',
                'show-download-progress': 'true', 'problem-matcher': 'false',
            },
        },
        {
            'name': 'Verify selected Temurin JDK', 'shell': 'bash',
            'run': command + ' jdk',
            'env': {
                'PIPEBRIDGE_TOOL_SCRIPT': script_path,
                'PIPEBRIDGE_JAVA_PATH': '${{ steps.pipebridge_setup_java.outputs.path }}',
                'PIPEBRIDGE_JAVA_VERSION': '${{ steps.pipebridge_setup_java.outputs.version }}',
                'PIPEBRIDGE_EXPECTED_JAVA': requested.version,
            },
        },
    ]

    if resolution.maven_scoped:
        from .mavenadapter import SCRIPT_PATH as MAVEN_PATH
        maven_script = script_path[:-len(SCRIPT_PATH)] + MAVEN_PATH
        steps.append({"name": "Install pinned Apache Maven", "shell": "bash",
                      "run": 'python3 "$GITHUB_WORKSPACE/$PIPEBRIDGE_TOOL_SCRIPT" setup',
                      "env": {"PIPEBRIDGE_TOOL_SCRIPT": maven_script,
                              "PIPEBRIDGE_JAVA_PATH": "${{ steps.pipebridge_setup_java.outputs.path }}"}})
    if resolution.gradle_scoped:
        from .gradleadapter import SCRIPT_PATH as GRADLE_PATH
        gradle_script = script_path[:-len(SCRIPT_PATH)] + GRADLE_PATH
        steps.append({"name": "Install pinned Gradle", "shell": "bash",
                      "run": 'python3 "$GITHUB_WORKSPACE/$PIPEBRIDGE_TOOL_SCRIPT" setup',
                      "env": {"PIPEBRIDGE_TOOL_SCRIPT": gradle_script,
                              "PIPEBRIDGE_JAVA_PATH": "${{ steps.pipebridge_setup_java.outputs.path }}"}})
    return steps
