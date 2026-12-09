"""Fail closed before translated tool consumers; evidence stays in job logs."""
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
