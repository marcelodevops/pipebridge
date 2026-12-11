"""Code-owned generated Gradle runtime, emitted only for eligible mappings."""
from pathlib import Path

SCRIPT_PATH = "scripts/pipebridge_gradle.py"


def script_source() -> str:
    return Path(__file__).with_name("gradleruntime.py").read_text(encoding="utf-8")
