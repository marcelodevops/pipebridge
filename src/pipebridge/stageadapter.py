"""Bounded single-stage tool code generation; no source execution at conversion."""
from dataclasses import replace
import shlex

from .tooladapter import adapter_steps, SCRIPT_PATH, VERIFIER_SCRIPT

LAUNCHER_PATH = "scripts/pipebridge_stage_tools.py"
LAUNCHER = r'''"""Bounded generated stage-tool launcher."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

KEYS = ("JAVA_HOME", "PATH", "JAVA_HOME_17_X64", "JAVA_HOME_21_X64")
CONTROL = ("PB_SCOPE_HOME", "PB_SCOPE_VERSION", "PB_SCOPE_EXPECTED",
           "PIPEBRIDGE_STAGE_LAUNCHER", "PIPEBRIDGE_STAGE_SCRIPT")
MAX_BYTES = 65536
VERIFIER = Path(__file__).resolve().with_name("pipebridge_tools.py")


def state_path() -> Path:
    root = Path(os.environ["RUNNER_TEMP"])
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("invalid runner temp directory")
    return root / "pipebridge-stage-scope.json"


def snapshot(path: Path, environ: dict[str, str]) -> None:
    data = json.dumps({key: environ.get(key) for key in KEYS}).encode()
    if len(data) > MAX_BYTES:
        raise ValueError("baseline too large")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(data)


def load(path: Path) -> dict[str, str | None]:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise ValueError("invalid baseline file permissions")
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("baseline too large")
    def unique(pairs):
        values = {}
        for key, value in pairs:
            if key in values:
                raise ValueError("duplicate baseline key")
            values[key] = value
        return values
    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data, dict) or set(data) != set(KEYS):
        raise ValueError("invalid baseline fields")
    if any(value is not None and (not isinstance(value, str) or "\x00" in value)
           for value in data.values()):
        raise ValueError("invalid baseline value")
    if not data["PATH"]:
        raise ValueError("missing baseline PATH")
    return data


def restored_environment(baseline: dict[str, str | None], incoming: dict[str, str]) -> dict[str, str]:
    env = dict(incoming)
    for key in CONTROL:
        env.pop(key, None)
    for key in KEYS:
        value = baseline[key]
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def selected_environment(baseline, incoming):
    env = restored_environment(baseline, incoming)
    expected = incoming.get("PB_SCOPE_EXPECTED", "")
    if not re.fullmatch(r"(17|21)\.0\.[0-9]{1,3}\+[0-9]{1,3}", expected):
        raise ValueError("invalid requested stage JDK")
    home = Path(incoming.get("PB_SCOPE_HOME", ""))
    if not home.is_absolute() or not home.is_dir():
        raise ValueError("invalid stage JDK home")
    home = home.resolve(strict=True)
    env["JAVA_HOME"] = str(home)
    env["PATH"] = str(home / "bin") + os.pathsep + env["PATH"]
    # The setup action's version-specific export is not Jenkins scope: retain baseline value.
    verify_env = dict({key: env[key] for key in KEYS if key in env}, PIPEBRIDGE_EXPECTED_JAVA=expected,
                      PIPEBRIDGE_JAVA_PATH=str(home),
                      PIPEBRIDGE_JAVA_VERSION=incoming.get("PB_SCOPE_VERSION", ""))
    subprocess.run([sys.executable, str(VERIFIER), "jdk"], env=verify_env, check=True)
    return env


def main(argv: list[str]) -> int:
    path = state_path()
    if argv == ["snapshot"]:
        snapshot(path, dict(os.environ))
        return 0
    if len(argv) < 3 or argv[0] not in ("baseline", "selected") or argv[1] != "--":
        raise ValueError("expected snapshot or baseline/selected -- script [args]")
    baseline = load(path)
    incoming = dict(os.environ)
    # A deliberate PATH/JAVA_HOME change between source steps is not silently discarded.
    if any(incoming.get(key) != baseline[key] for key in ("PATH", "JAVA_HOME")):
        raise ValueError("tool environment drift")
    env = (selected_environment(baseline, incoming) if argv[0] == "selected"
           else restored_environment(baseline, incoming))
    # The script is a separate argv entry, never interpreted as launcher code.
    os.execve("/bin/bash", ["bash", "--noprofile", "--norc", "-eo", "pipefail", "--", *argv[2:]], env)
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print("Pipebridge scoped launcher failed closed", file=sys.stderr)
        raise SystemExit(1)
'''


def script_name(stage_index, step_index):
    return f"scripts/_stage_tools/stage-{stage_index}-step-{step_index}.sh"


def stage_scripts(analysis):
    scripts = {SCRIPT_PATH: VERIFIER_SCRIPT, LAUNCHER_PATH: LAUNCHER}
    for i, stage in enumerate(analysis.pipeline.stages, 1):
        for j, step in enumerate(stage.steps, 1):
            scripts[script_name(i, j)] = (step.text if step.kind == "sh" else
                                          "printf '%s\\n' " + shlex.quote(step.text)) + "\n"
    return scripts


def setup_steps(resolution, entry, verifier_path, *, scoped=False):
    steps = adapter_steps(replace(resolution, entries=(entry,), stage_scoped=False), verifier_path)
    if scoped:
        setup = steps[1]
        setup["id"] = "pipebridge_stage_jdk"
        setup["name"] = "Install scoped Temurin JDK"
        setup["with"]["set-default"] = "false"
        setup["with"]["settings-path"] += "-stage"
        return [setup]
    return steps
